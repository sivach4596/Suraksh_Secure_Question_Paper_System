import io
import threading

_face_lock = threading.Lock()


class FaceServiceUnavailableError(RuntimeError):
    """Raised when the optional face_recognition dependency is not installed."""


def _face_recognition():
    """Load the optional camera/ML stack only when a face operation is used.

    This keeps API startup and deterministic tests that mock face operations
    independent of heavyweight model and numerical-library imports.
    """
    try:
        import face_recognition
    except ImportError as exc:
        raise FaceServiceUnavailableError(
            "Face recognition is unavailable on the server because the 'face_recognition' package is not installed."
        ) from exc

    return face_recognition


def load_face_image(image_bytes: bytes, max_edge: int = 720):
    if not image_bytes:
        raise ValueError("No image received")
    import numpy as np
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(image_bytes)) as source:
            image = ImageOps.exif_transpose(source)
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > 40_000_000:
                raise ValueError("Image dimensions exceed the supported limit")
            image = image.convert("RGB")
            image.thumbnail((max_edge, max_edge), Image.Resampling.BILINEAR)
            return np.asarray(image)
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid or unsupported face image") from exc


def detect_faces(image_bytes: bytes):
    image = load_face_image(image_bytes, max_edge=480)
    with _face_lock:
        face_recognition = _face_recognition()
        locations = face_recognition.face_locations(image)
    return locations


def detect_faces_with_meta(image_bytes: bytes):
    """Lightweight single-frame probe for live camera positioning feedback.

    Returns only face count and bounding box; never stores image bytes or marks
    a session as live. Non-blocking under lock so liveness/verify always win.
    """
    image = load_face_image(image_bytes, max_edge=480)
    height, width = image.shape[:2]
    if not _face_lock.acquire(blocking=False):
        return {"face_count": 0, "status": "busy", "box": None, "frame_size": [width, height]}
    try:
        face_recognition = _face_recognition()
        locations = face_recognition.face_locations(image)
    finally:
        _face_lock.release()
    count = len(locations)
    if count == 0:
        return {"face_count": 0, "status": "no_face", "box": None, "frame_size": [width, height]}
    if count > 1:
        return {"face_count": count, "status": "multiple_faces", "box": None, "frame_size": [width, height]}
    top, right, bottom, left = locations[0]
    return {
        "face_count": 1,
        "status": "ok",
        "box": [int(top), int(right), int(bottom), int(left)],
        "frame_size": [width, height],
    }


def encode_face(image_bytes: bytes):
    """
    Convert uploaded image bytes into a 128-dimensional face encoding.
    Exactly one face must be present.
    """
    image = load_face_image(image_bytes)
    with _face_lock:
        face_recognition = _face_recognition()
        locations = face_recognition.face_locations(image)

        if len(locations) == 0:
            raise ValueError("No face detected")

        if len(locations) > 1:
            raise ValueError("Multiple faces detected")

        encodings = face_recognition.face_encodings(
            image,
            known_face_locations=locations,
        )

        if not encodings:
            raise ValueError("Unable to encode face")

        return encodings[0].tolist()


def compare_faces(
    stored_encoding: list,
    captured_encoding: list,
    tolerance: float = 0.50,
):
    import numpy as np

    face_recognition = _face_recognition()
    stored_encoding = np.array(
        stored_encoding,
        dtype=np.float64,
    )

    captured_encoding = np.array(
        captured_encoding,
        dtype=np.float64,
    )

    result = face_recognition.compare_faces(
        [stored_encoding],
        captured_encoding,
        tolerance=tolerance,
    )

    distance = face_recognition.face_distance(
        [stored_encoding],
        captured_encoding,
    )[0]

    return {
        "matched": bool(result[0]),
        "distance": float(distance),
    }


def check_liveness(frame_bytes_list: list):
    """
    Basic multi-frame liveness check.

    Requires:
    - at least 3 frames
    - exactly one face in every frame
    - face position/size should change slightly between frames

    This is a basic project-level anti-spoofing layer.
    It is NOT a production-grade biometric liveness detector.
    """

    if len(frame_bytes_list) < 3:
        return {
            "live": False,
            "reason": "Not enough frames for liveness check",
        }

    images = [load_face_image(fb, max_edge=480) for fb in frame_bytes_list]
    face_data = []
    with _face_lock:
        face_recognition = _face_recognition()
        for image in images:
            locations = face_recognition.face_locations(image)

            if len(locations) == 0:
                return {
                    "live": False,
                    "reason": "Face missing in one or more frames",
                }

            if len(locations) > 1:
                return {
                    "live": False,
                    "reason": "Multiple faces detected",
                }

            top, right, bottom, left = locations[0]

            width = right - left
            height = bottom - top

            center_x = (left + right) / 2
            center_y = (top + bottom) / 2

            face_data.append({
                "center_x": center_x,
                "center_y": center_y,
                "width": width,
                "height": height,
            })

    movement = 0.0

    for i in range(1, len(face_data)):
        previous = face_data[i - 1]
        current = face_data[i]

        movement += (
            abs(current["center_x"] - previous["center_x"])
            + abs(current["center_y"] - previous["center_y"])
            + abs(current["width"] - previous["width"])
            + abs(current["height"] - previous["height"])
        )

    movement /= len(face_data) - 1

    if movement < 2.0:
        return {
            "live": False,
            "reason": "Insufficient facial movement detected",
            "movement_score": float(movement),
        }

    return {
        "live": True,
        "reason": "Live face detected",
        "movement_score": float(movement),
    }
