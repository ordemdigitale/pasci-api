import os
import uuid
from typing import Optional

from fastapi import HTTPException, UploadFile

from app.core.config import settings


FORMALISATION_ALLOWED_EXTENSIONS = {"pdf", "doc", "docx", "jpg", "jpeg", "png", "webp"}
FORMALISATION_FILE_MAX_SIZE = 10 * 1024 * 1024

# Pièces jointes des messages groupés : documents, images, audio et vidéo.
# Elles ne voyagent pas dans l'email (une pièce lourde expédiée en nombre
# dégrade la réputation d'expédition de toute la plateforme) : le message
# porte un lien de téléchargement vers le fichier déposé.
MESSAGE_ATTACHMENT_EXTENSIONS = {
    "pdf", "doc", "docx", "odt", "xls", "xlsx", "ods", "ppt", "pptx", "txt", "csv", "zip",
    "jpg", "jpeg", "png", "webp", "gif",
    "mp3", "m4a", "aac", "ogg", "oga", "wav",
    "mp4", "mov", "webm", "m4v",
}
MESSAGE_ATTACHMENT_MAX_SIZE = 25 * 1024 * 1024


def save_message_attachment(file: UploadFile) -> tuple:
    """
    Enregistre une pièce jointe de message groupé.
    Retourne (chemin relatif, taille en octets).
    """
    nom = file.filename or ""
    extension = nom.rsplit(".", 1)[-1].lower() if "." in nom else ""
    if extension not in MESSAGE_ATTACHMENT_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"« {nom} » : format non accepté. Formats acceptés : "
                   f"{', '.join(sorted(MESSAGE_ATTACHMENT_EXTENSIONS))}.",
        )

    dossier_relatif = "messages-groupes"
    os.makedirs(os.path.join(settings.UPLOAD_DIR, dossier_relatif), exist_ok=True)
    chemin_relatif = f"{dossier_relatif}/{uuid.uuid4()}.{extension}"
    chemin = os.path.join(settings.UPLOAD_DIR, chemin_relatif)

    ecrits = 0
    try:
        with open(chemin, "wb") as tampon:
            while bloc := file.file.read(1024 * 1024):
                ecrits += len(bloc)
                if ecrits > MESSAGE_ATTACHMENT_MAX_SIZE:
                    raise HTTPException(
                        status_code=400,
                        detail=f"« {nom} » dépasse {MESSAGE_ATTACHMENT_MAX_SIZE // (1024 * 1024)} Mo.",
                    )
                tampon.write(bloc)
    except HTTPException:
        if os.path.exists(chemin):
            os.remove(chemin)
        raise

    return chemin_relatif, ecrits


def save_supporting_document(
    file: Optional[UploadFile],
    field_name: str,
    relative_dir: str = "osc-justificatifs",
) -> Optional[str]:
    if not file or not file.filename:
        return None

    file_extension = file.filename.split(".")[-1].lower()
    if file_extension not in FORMALISATION_ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail={
                "type": "validation_error",
                "errors": [
                    {
                        "field": field_name,
                        "message": (
                            "Format invalide. Formats acceptés: "
                            f"{', '.join(sorted(FORMALISATION_ALLOWED_EXTENSIONS))}."
                        ),
                    }
                ],
            },
        )

    upload_dir = os.path.join(settings.UPLOAD_DIR, relative_dir)
    os.makedirs(upload_dir, exist_ok=True)

    filename = f"{uuid.uuid4()}.{file_extension}"
    relative_path = f"{relative_dir}/{filename}"
    file_path = os.path.join(settings.UPLOAD_DIR, relative_path)
    bytes_written = 0
    try:
        with open(file_path, "wb") as buffer:
            while chunk := file.file.read(1024 * 1024):
                bytes_written += len(chunk)
                if bytes_written > FORMALISATION_FILE_MAX_SIZE:
                    raise HTTPException(
                        status_code=400,
                        detail={
                            "type": "validation_error",
                            "errors": [
                                {
                                    "field": field_name,
                                    "message": "Le fichier ne doit pas dépasser 10 Mo.",
                                }
                            ],
                        },
                    )
                buffer.write(chunk)
    except HTTPException:
        if os.path.exists(file_path):
            os.remove(file_path)
        raise

    return relative_path


def save_formalisation_file(file: Optional[UploadFile]) -> Optional[str]:
    return save_supporting_document(
        file,
        field_name="document_formalisation_file",
        relative_dir="osc-formalisation",
    )
