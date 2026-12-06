from typing import Optional
from pathlib import Path
import io
import shutil
import tempfile
from PIL import Image, ImageOps
try:  # lets the backend read iPhone HEIC photos
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .db import init_db, connect
from .recognition import predict_foods, model_status
from .food_import import sync_foods

ROOT = Path(__file__).resolve().parent.parent
# Only the newest photo is kept (overwritten each time); not tracked by git.
CAPTURES_DIR = Path(__file__).resolve().parent / "captures"
app = FastAPI(title="AddGram API", version="0.1.0")
app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")

@app.on_event("startup")
def startup():
    init_db()
    sync_foods()  # load data/foods.csv (food_id = YOLO class name)
    print(model_status())

class AddMealRequest(BaseModel):
    class_name: str
    weight_g: float

class SelectFoodRequest(BaseModel):
    class_name: str
    weight_g: Optional[float] = None  # lets you pick a food without a Pi photo

def get_food(class_name):
    with connect() as c:
        row = c.execute("SELECT * FROM foods WHERE class_name=?", (class_name,)).fetchone()
        return dict(row) if row else None

def nutrition_for(food, weight_g):
    factor = float(weight_g) / 100.0
    return {
        "kcal": round(food["kcal"] * factor, 2),
        "protein_g": round(food["protein_g"] * factor, 2),
        "carbs_g": round(food["carbs_g"] * factor, 2),
        "fat_g": round(food["fat_g"] * factor, 2),
    }

def per_100g(food):
    return {"kcal": food["kcal"], "protein_g": food["protein_g"],
            "carbs_g": food["carbs_g"], "fat_g": food["fat_g"]}


def recognize(image_path: Path, weight_g=None, total_weight_g=None, source="upload"):
    """Run the model on a saved image and store the result as the page's
    current result. weight_g may be None (photo without a known portion):
    the guesses still come back, with kcal per 100 g, and the page uses the
    weight set by hand or the live scale weight instead."""
    import json

    try:
        predictions = predict_foods(str(image_path))
    except Exception as error:
        raise HTTPException(500, f"Food recognition failed: {error}")

    has_weight = weight_g is not None and weight_g > 0
    enriched = []
    for prediction in predictions:
        food = get_food(prediction["class_name"])
        if food:
            enriched.append({
                **prediction,
                "display_name": food["display_name"],
                "state": food["state"],
                "per_100g": per_100g(food),
                "nutrition": nutrition_for(food, weight_g) if has_weight else None,
            })

    result = {
        "weight_g": round(weight_g, 1) if has_weight else None,
        "total_weight_g": round(total_weight_g, 1) if total_weight_g is not None else None,
        "source": source,
        "predictions": enriched,
        "selected_class": enriched[0]["class_name"] if enriched else None,
        "message": "Confirm the prediction or select a food manually.",
    }
    with connect() as c:
        c.execute(
            "INSERT OR REPLACE INTO app_state(key,value) VALUES('latest',?)",
            (json.dumps(result),)
        )
    return result


@app.get("/", response_class=HTMLResponse)
def home():
    return (ROOT / "web" / "index.html").read_text(encoding="utf-8")

@app.get("/health")
def health():
    return {"status": "ok"}
class WeightUpdate(BaseModel):
    weight_g: float


# The Pi posts every ~1 s. If nothing arrived for this long, the scale
# is shown as disconnected instead of freezing on the last value.
LIVE_WEIGHT_STALE_S = 5.0


@app.post("/weight/update")
def update_weight(req: WeightUpdate):
    import json
    import time

    with connect() as c:
        c.execute(
            "INSERT OR REPLACE INTO app_state(key, value) VALUES('live_weight', ?)",
            (json.dumps({"weight_g": req.weight_g, "ts": time.time()}),)
        )
    return {"received": True}


@app.get("/weight")
def get_weight():
    import json
    import time

    with connect() as c:
        row = c.execute(
            "SELECT value FROM app_state WHERE key='live_weight'"
        ).fetchone()

    data = json.loads(row["value"]) if row and row["value"] else None
    if not isinstance(data, dict):  # missing, or old plain-number format
        return {"weight": 0.0, "unit": "g", "connected": False, "age_s": None}

    age = time.time() - float(data.get("ts", 0))
    return {
        "weight": round(float(data["weight_g"]), 1),
        "unit": "g",
        "connected": age <= LIVE_WEIGHT_STALE_S,
        "age_s": round(age, 1),
    }

@app.get("/foods")
def foods():
    with connect() as c:
        rows = c.execute("SELECT class_name, display_name, state FROM foods ORDER BY display_name").fetchall()
    return [dict(r) for r in rows]

async def receive_image(image: UploadFile) -> Path:
    """Validate an uploaded image and copy it to a temp file. Caller deletes it."""
    if image.content_type and not image.content_type.startswith("image/"):
        raise HTTPException(400, "Please upload an image file")

    data = await image.read()
    await image.close()
    if not data or len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, "The image is empty" if not data else "Image must be smaller than 10 MB")

    # Re-save every upload as a plain RGB JPEG. Photos from phones or the web are
    # often WebP/AVIF/PNG with a .jpg name, or rotated only by an EXIF tag;
    # OpenCV inside the model can't read some of those ("Image Read Error").
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = img.format
            img = ImageOps.exif_transpose(img).convert("RGB")
            with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg") as tmp:
                img.save(tmp, "JPEG", quality=92)
                image_path = Path(tmp.name)
    except Exception as exc:
        print(f"Could not read uploaded image {image.filename}: {exc}")
        raise HTTPException(400, "Could not read this image. Try a JPG or PNG photo.")
    print(f"Received {image.filename} ({fmt}, {len(data) // 1024} KB)")
    return image_path


def save_latest_photo(image_path: Path, source: str, weight_g=None, total_weight_g=None):
    """Keep a copy of the newest photo so the web page can show it."""
    import json
    import time

    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
    for old in CAPTURES_DIR.glob("latest.*"):
        old.unlink(missing_ok=True)
    target = CAPTURES_DIR / f"latest{image_path.suffix}"
    shutil.copyfile(image_path, target)

    info = {
        "ts": time.time(),
        "file": target.name,
        "source": source,
        "weight_g": round(weight_g, 1) if weight_g is not None else None,
        "total_weight_g": round(total_weight_g, 1) if total_weight_g is not None else None,
    }
    with connect() as c:
        c.execute(
            "INSERT OR REPLACE INTO app_state(key, value) VALUES('latest_photo', ?)",
            (json.dumps(info),)
        )
    return info


def latest_photo_info():
    import json
    with connect() as c:
        row = c.execute("SELECT value FROM app_state WHERE key='latest_photo'").fetchone()
    info = json.loads(row["value"]) if row and row["value"] else None
    if not info or not (CAPTURES_DIR / info["file"]).exists():
        return None
    # ?v= changes with every new photo so the browser never shows a cached old one.
    return {**info, "url": f"/photo/latest?v={int(info['ts'] * 1000)}"}


@app.get("/photo/latest")
def photo_latest():
    info = latest_photo_info()
    if info is None:
        raise HTTPException(404, "No photo yet")
    return FileResponse(CAPTURES_DIR / info["file"], headers={"Cache-Control": "no-store"})


@app.post("/photo")
async def photo_only(
    image: UploadFile = File(...),
    total_weight_g: Optional[float] = Form(None),
    source: str = Form("pi-manual"),
):
    """Photo without a known portion weight (the Pi uses this when the scale
    is empty or not calibrated). The food is still recognized; the page
    supplies the weight (typed or live) for the calories."""
    image_path = await receive_image(image)
    try:
        info = save_latest_photo(image_path, source, None, total_weight_g)
        result = recognize(image_path, None, total_weight_g, source)
    finally:
        image_path.unlink(missing_ok=True)
    return {"saved": True, "photo": info, "result": result}


class IdentifyRequest(BaseModel):
    weight_g: Optional[float] = None  # None: use the weight logged with the photo


@app.post("/photo/latest/identify")
def identify_latest_photo(req: IdentifyRequest):
    """"Identify food" button under the scale photo: run recognition again
    on the newest stored photo, optionally with a different weight."""
    info = latest_photo_info()
    if info is None:
        raise HTTPException(404, "No photo from the scale yet")
    weight = req.weight_g if req.weight_g and req.weight_g > 0 else info.get("weight_g")
    return recognize(CAPTURES_DIR / info["file"], weight, info.get("total_weight_g"), info["source"])


# TEMPORARY (testing): lets the web page ask the Pi to take a photo now.
# Remove together with the "Take photo now" button during cleanup.
@app.post("/photo/take")
def take_photo():
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO app_state(key, value) VALUES('pending_command', 'photo')")
    set_photo_status("Waiting for the Pi to pick up the request...")
    return {"queued": True, "command": "photo"}


class PhotoStatus(BaseModel):
    message: str
    failed: bool = False  # True: the photo will not come, re-enable the button


def set_photo_status(message: str, failed: bool = False):
    """TEMPORARY: progress of the "Take photo now" request, shown under the button."""
    import json
    import time
    with connect() as c:
        c.execute(
            "INSERT OR REPLACE INTO app_state(key, value) VALUES('photo_status', ?)",
            (json.dumps({"message": message, "failed": failed, "ts": time.time()}),)
        )


def photo_status_info():
    import json
    with connect() as c:
        row = c.execute("SELECT value FROM app_state WHERE key='photo_status'").fetchone()
    return json.loads(row["value"]) if row and row["value"] else None


@app.post("/photo/status")
def photo_status(req: PhotoStatus):
    """TEMPORARY: the Pi reports what happened to a requested photo
    (taking it, uploaded, or the exact error), so the page can show it."""
    print("Pi photo status:", req.message)
    set_photo_status(req.message[:500], req.failed)
    return {"ok": True}


@app.post("/measurement")
async def measurement(
    weight_g: float = Form(..., description="Portion weight: food added since the last baseline"),
    image: UploadFile = File(...),
    total_weight_g: Optional[float] = Form(None, description="Whole scale reading, for display only"),
    source: str = Form("upload", description="pi-auto, pi-manual or upload (phone page)"),
):
    # weight_g is the portion that was just added (the Pi subtracts what was
    # already on the scale). Nutrition is always calculated from weight_g.
    if weight_g <= 0 or weight_g > 20000:
        raise HTTPException(
            400,
            "Weight must be greater than zero and no more than 20000 g"
        )

    image_path = await receive_image(image)
    try:
        save_latest_photo(image_path, source, weight_g, total_weight_g)
        return recognize(image_path, weight_g, total_weight_g, source)
    finally:
        image_path.unlink(missing_ok=True)

@app.get("/latest")
def latest():
    import json
    with connect() as c:
        row = c.execute("SELECT value FROM app_state WHERE key='latest'").fetchone()
        cmd = c.execute("SELECT value FROM app_state WHERE key='pending_command'").fetchone()
    return {"result": json.loads(row["value"]) if row and row["value"] else None,
            "pending_command": cmd["value"] if cmd else "",
            "photo": latest_photo_info(),
            "photo_status": photo_status_info()}

@app.post("/select")
def select_food(req: SelectFoodRequest):
    import json
    with connect() as c:
        food = c.execute("SELECT * FROM foods WHERE class_name=?", (req.class_name,)).fetchone()
        if not food:
            raise HTTPException(404, "Food not found in database")
        food = dict(food)

        row = c.execute("SELECT value FROM app_state WHERE key='latest'").fetchone()
        result = json.loads(row["value"]) if row and row["value"] else None
        if req.weight_g is not None and req.weight_g > 0:
            # Manual / live weight from the page overrides the stored one.
            if result is None:
                result = {"total_weight_g": None, "predictions": [],
                          "message": "Food selected manually."}
            result["weight_g"] = round(req.weight_g, 1)
        elif result is None or not result.get("weight_g"):
            raise HTTPException(400, "Set a weight first (scale or manual) before choosing a food.")

        result["selected_class"] = req.class_name
        result["selected_food"] = {
            "class_name": req.class_name, "display_name": food["display_name"],
            "state": food["state"], "per_100g": per_100g(food),
            "nutrition": nutrition_for(food, result["weight_g"])
        }
        c.execute("INSERT OR REPLACE INTO app_state(key,value) VALUES('latest',?)",
                  (json.dumps(result),))
    return result

@app.post("/meal/add")
def add_to_meal(req: AddMealRequest):
    if req.weight_g <= 0:
        raise HTTPException(400, "Weight must be greater than zero")
    with connect() as c:
        food = c.execute("SELECT * FROM foods WHERE class_name=?", (req.class_name,)).fetchone()
        if not food:
            raise HTTPException(404, "Food not found")
        food = dict(food)
        meal = c.execute("SELECT id FROM meals ORDER BY id DESC LIMIT 1").fetchone()
        if not meal:
            c.execute("INSERT INTO meals DEFAULT VALUES")
            meal_id = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        else:
            meal_id = meal["id"]
        n = nutrition_for(food, req.weight_g)
        c.execute("""INSERT INTO meal_items(meal_id,food_id,weight_g,kcal,protein_g,carbs_g,fat_g)
                     VALUES(?,?,?,?,?,?,?)""",
                  (meal_id, food["id"], req.weight_g, n["kcal"], n["protein_g"], n["carbs_g"], n["fat_g"]))
    return {"added": True, "nutrition": n}

@app.get("/meal")
def meal():
    with connect() as c:
        meal_row = c.execute("SELECT id FROM meals ORDER BY id DESC LIMIT 1").fetchone()
        if not meal_row:
            return {"items": [], "totals": {"kcal": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0}}
        rows = c.execute("""SELECT mi.id AS item_id, f.display_name, f.state,
       mi.weight_g, mi.kcal, mi.protein_g,
       mi.carbs_g, mi.fat_g
                            FROM meal_items mi JOIN foods f ON f.id=mi.food_id
                            WHERE mi.meal_id=? ORDER BY mi.id""", (meal_row["id"],)).fetchall()
    items = [dict(r) for r in rows]
    totals = {k: round(sum(float(i[k]) for i in items), 2)
              for k in ("kcal", "protein_g", "carbs_g", "fat_g")}
    return {"items": items, "totals": totals}

@app.delete("/meal/item/{item_id}")
def remove_meal_item(item_id: int):
    with connect() as c:
        result = c.execute(
            "DELETE FROM meal_items WHERE id=?",
            (item_id,)
        )

        if result.rowcount == 0:
            raise HTTPException(404, "Meal item not found")

    return {"removed": True, "item_id": item_id}

@app.post("/tare")
def tare():
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO app_state(key, value) VALUES('pending_command', 'tare')")
    return {"queued": True, "command": "tare"}

@app.get("/command")
def command():
    with connect() as c:
        row = c.execute("SELECT value FROM app_state WHERE key='pending_command'").fetchone()
        value = row["value"] if row else ""
        if value:
            c.execute("UPDATE app_state SET value='' WHERE key='pending_command'")
    if value == "photo":
        set_photo_status("The Pi got the request and is taking the photo...")
    return {"command": value or ""}
