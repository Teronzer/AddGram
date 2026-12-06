import os
from pathlib import Path

_model = None
_model_path = Path(os.getenv("ADDGRAM_MODEL", Path(__file__).parent / "models" / "best.pt"))

def model_status():
    """Load the model once and report what it can recognize (used at startup)."""
    global _model
    if not _model_path.exists():
        return f"No model at {_model_path}: recognition is off, pick foods by hand."
    try:
        from ultralytics import YOLO
        if _model is None:
            _model = YOLO(str(_model_path))
        return f"Loaded {_model_path.name} with classes: {', '.join(_model.names.values())}"
    except Exception as exc:
        return f"Could not load {_model_path}: {exc}"


def predict_foods(image_path: str, top_k: int = 3):
    """Return [{class_name, confidence}]. Empty list means no model is installed."""
    global _model
    if not _model_path.exists():
        return []
    try:
        from ultralytics import YOLO
        if _model is None:
            _model = YOLO(str(_model_path))
        results = _model.predict(source=image_path, verbose=False)
        if not results:
            print(f"Food recognition error: the model could not read {image_path}")
            return []
        probs = results[0].probs
        if probs is None:
            return []
        names = results[0].names
        indices = probs.top5[:top_k]
        return [
            {"class_name": str(names[int(i)]), "confidence": float(probs.data[int(i)].item())}
            for i in indices
        ]
    except Exception as exc:
        print(f"Food recognition error: {exc}")
        return []
