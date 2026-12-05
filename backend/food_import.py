"""Load data/foods.csv into the foods table.

The backend runs this on every startup, so editing the CSV and restarting
the backend is enough. scripts/import_foods.py does the same by hand.

food_id must be exactly the YOLO class name (the dataset folder name) for
foods the model can recognize. Other rows can only be picked by hand.
"""

import csv
from pathlib import Path

from .db import init_db, connect

CSV_PATH = Path(__file__).resolve().parent.parent / "data" / "foods.csv"
REQUIRED_COLUMNS = {"food_id", "name", "calories", "protein", "carbs", "fat"}


def get_state(food_id):
    """Fallback when the CSV has no state column (older CSV files)."""
    food_id = food_id.lower()
    if "raw" in food_id:
        return "raw"
    if "cooked" in food_id:
        return "cooked"
    if "as sold" in food_id:
        return "as sold"
    if "whole" in food_id:
        return "whole"
    return "unspecified"


def import_foods(csv_path=CSV_PATH):
    """Insert or update every food in the CSV, and remove foods that are no
    longer in it (unless a logged meal still uses them).
    Returns the number imported."""
    init_db()
    imported = 0
    seen = []
    with Path(csv_path).open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not REQUIRED_COLUMNS.issubset(reader.fieldnames or []):
            raise ValueError(f"CSV must contain these columns: {REQUIRED_COLUMNS}")

        with connect() as conn:
            for row in reader:
                food_id = row["food_id"].strip()
                name = row["name"].strip()
                if not food_id or not name:
                    continue
                conn.execute("""
                    INSERT INTO foods (
                        class_name, display_name, state,
                        kcal, protein_g, carbs_g, fat_g,
                        source, source_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(class_name) DO UPDATE SET
                        display_name = excluded.display_name,
                        state = excluded.state,
                        kcal = excluded.kcal,
                        protein_g = excluded.protein_g,
                        carbs_g = excluded.carbs_g,
                        fat_g = excluded.fat_g,
                        source = excluded.source,
                        source_id = excluded.source_id
                """, (
                    food_id, name,
                    (row.get("state") or "").strip() or get_state(food_id),
                    float(row["calories"]), float(row["protein"]),
                    float(row["carbs"]), float(row["fat"]),
                    "custom_csv", food_id,
                ))
                imported += 1
                seen.append(food_id)

            if seen:
                marks = ",".join("?" * len(seen))
                conn.execute(f"""
                    DELETE FROM foods
                    WHERE class_name NOT IN ({marks})
                      AND id NOT IN (SELECT food_id FROM meal_items)
                """, seen)
    return imported


def sync_foods():
    """Called on backend startup: keep the foods table in step with the CSV."""
    n = import_foods()
    print(f"Loaded {n} foods from {CSV_PATH.name}")
