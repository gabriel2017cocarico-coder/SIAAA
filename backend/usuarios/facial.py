"""
usuarios/facial.py

Extracción de descriptores faciales y comparación biométrica ligera sobre
capturas JPEG (Pillow + NumPy), sin depender de compilaciones C++ externas.
"""

import base64
import binascii
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps


MAX_FRAME_BYTES = 2 * 1024 * 1024  # 2 MB por captura
MIN_FRAMES = 3
MAX_FRAMES = 10
UMBRAL_CONSISTENCIA_REGISTRO = 0.72
UMBRAL_VERIFICACION = 0.80


class ErrorBiometriaFacial(ValueError):
    """Error de validación o calidad en las capturas faciales."""


def _decodificar_imagen(frame_b64: str) -> Image.Image:
    if not isinstance(frame_b64, str) or not frame_b64.strip():
        raise ErrorBiometriaFacial("Se recibió una captura vacía.")

    contenido = frame_b64.strip()
    if "," in contenido and contenido.startswith("data:image"):
        contenido = contenido.split(",", 1)[1]

    try:
        crudo = base64.b64decode(contenido, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ErrorBiometriaFacial("Formato de imagen base64 inválido.") from exc

    if len(crudo) > MAX_FRAME_BYTES:
        raise ErrorBiometriaFacial("Una captura excede el tamaño máximo permitido (2 MB).")

    try:
        img = Image.open(BytesIO(crudo))
        img.load()
        return img.convert("RGB")
    except Exception as exc:
        raise ErrorBiometriaFacial("No se pudo leer la imagen capturada.") from exc


def _extraer_vector(img: Image.Image) -> np.ndarray:
    """
    Extrae un descriptor L2-normalizado de la región central del óvalo facial:
    - Parche gris normalizado por iluminación (24x24)
    - Magnitud de gradientes Sobel (16x16) para capturar rasgos estructurales
    """
    w, h = img.size
    if w < 64 or h < 64:
        raise ErrorBiometriaFacial("La resolución de la cámara es demasiado baja.")

    # Región del óvalo guía en FaceCaptureModal.vue
    crop = img.crop((int(w * 0.22), int(h * 0.12), int(w * 0.78), int(h * 0.86)))
    gris = ImageOps.autocontrast(crop.convert("L"), cutoff=1)

    arr_check = np.asarray(gris, dtype=np.float32)
    media = float(arr_check.mean())
    std = float(arr_check.std())
    if media < 18.0 or media > 245.0 or std < 8.0:
        raise ErrorBiometriaFacial(
            "La imagen está demasiado oscura, saturada o sin detalle facial. Mejore la iluminación e intente de nuevo."
        )

    # 1) Apariencia normalizada (24x24)
    patch = np.asarray(gris.resize((24, 24), Image.Resampling.BILINEAR), dtype=np.float32)
    p_std = float(patch.std()) or 1.0
    patch_norm = ((patch - float(patch.mean())) / p_std).flatten()

    # 2) Estructura por gradientes (18x18 -> 16x16 bordes)
    g18 = np.asarray(gris.resize((18, 18), Image.Resampling.BILINEAR), dtype=np.float32)
    gx = g18[1:-1, 2:] - g18[1:-1, :-2]
    gy = g18[2:, 1:-1] - g18[:-2, 1:-1]
    grad = np.hypot(gx, gy)
    g_norm_div = float(np.linalg.norm(grad)) or 1.0
    grad_norm = (grad / g_norm_div).flatten()

    # Combinación ponderada y normalización L2 final
    vec = np.concatenate([patch_norm * 0.55, grad_norm * 0.45]).astype(np.float32)
    norma = float(np.linalg.norm(vec))
    if norma == 0.0:
        raise ErrorBiometriaFacial("No se pudieron extraer rasgos faciales válidos.")
    return vec / norma


def _similitud_coseno(v1: np.ndarray, v2: np.ndarray) -> float:
    n1 = float(np.linalg.norm(v1))
    n2 = float(np.linalg.norm(v2))
    if n1 == 0.0 or n2 == 0.0:
        return 0.0
    return float(np.dot(v1, v2) / (n1 * n2))


def _validar_y_extraer_vectores(frames: list) -> list[np.ndarray]:
    if not isinstance(frames, list) or len(frames) < MIN_FRAMES:
        raise ErrorBiometriaFacial(f"Se requieren al menos {MIN_FRAMES} capturas faciales.")
    muestra = frames[:MAX_FRAMES]
    limpias = [f.strip() for f in muestra if isinstance(f, str)]
    if len(set(limpias)) < 2:
        raise ErrorBiometriaFacial("Las capturas son idénticas; realice el movimiento frente a la cámara.")

    return [_extraer_vector(_decodificar_imagen(f)) for f in muestra]


def procesar_registro_facial(frames: list) -> list[float]:
    """Valida consistencia entre capturas y devuelve el descriptor promedio normalizado."""
    vectores = _validar_y_extraer_vectores(frames)
    centroide = np.mean(vectores, axis=0)
    norma = float(np.linalg.norm(centroide))
    if norma == 0.0:
        raise ErrorBiometriaFacial("No se pudo construir la plantilla facial.")
    centroide = centroide / norma

    similitudes = [_similitud_coseno(v, centroide) for v in vectores]
    if min(similitudes) < UMBRAL_CONSISTENCIA_REGISTRO:
        raise ErrorBiometriaFacial(
            "Las capturas no muestran un rostro estable. Mantenga el rostro centrado e intente nuevamente."
        )
    return [round(float(x), 6) for x in centroide.tolist()]


def verificar_frames_contra_descriptor(
    frames: list,
    descriptor_guardado: list[float],
    umbral: float = UMBRAL_VERIFICACION,
) -> tuple[bool, float]:
    """Compara las capturas entrantes contra la plantilla registrada del usuario."""
    if not descriptor_guardado:
        return False, 0.0

    objetivo = np.asarray(descriptor_guardado, dtype=np.float32)
    vectores = _validar_y_extraer_vectores(frames)

    if len(vectores[0]) != len(objetivo):
        return False, 0.0

    puntajes = [_similitud_coseno(v, objetivo) for v in vectores]
    centroide = np.mean(vectores, axis=0)
    puntaje_centroide = _similitud_coseno(centroide, objetivo)
    puntaje_final = max(puntaje_centroide, float(np.median(puntajes)))
    return puntaje_final >= umbral, round(puntaje_final, 4)
