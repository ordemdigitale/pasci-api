# app/services/photos_actualite.py | Photos d'une actualité (ANNEXE 1, section D)
import os
import re
import unicodedata
import uuid
from datetime import date
from typing import Optional

from fastapi import HTTPException, UploadFile
from PIL import Image

from app.core.config import settings

PHOTO_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
PHOTO_TAILLE_MAX = 10 * 1024 * 1024
PHOTO_DIMENSIONS_MAX = (1920, 1920)
PHOTOS_MINIMUM = 5
DOSSIER_PHOTOS = "actualites-photos"


def _erreur(message: str, champ: str = "photos") -> None:
  raise HTTPException(
    status_code=400,
    detail={"type": "validation_error", "errors": [{"field": champ, "message": message}]},
  )


def nom_lisible(osc_nom: str, date_activite: Optional[date], numero: int) -> str:
  """[Nom OSC]_[Date]_[Numéro] : le renommage demandé par la fiche de collecte."""
  sans_accent = unicodedata.normalize("NFKD", osc_nom or "OSC").encode("ascii", "ignore").decode()
  base = re.sub(r"[^A-Za-z0-9]+", "-", sans_accent).strip("-")[:40] or "OSC"
  jour = (date_activite or date.today()).isoformat()
  return f"{base}_{jour}_{numero}"


def enregistrer_photo(
  fichier: UploadFile,
  osc_nom: str,
  date_activite: Optional[date],
  numero: int,
) -> dict:
  """
    Valide une photo (format, poids, orientation paysage), la redimensionne et
    l'enregistre sous [Nom OSC]_[Date]_[Numéro].jpg.

    Renvoie {"chemin", "nom_fichier"} ; lève une 400 explicite sinon.
  """
  nom_origine = fichier.filename or f"photo {numero}"
  if not fichier.filename:
    _erreur(f"Photo {numero} : aucun fichier fourni.")

  extension = fichier.filename.split(".")[-1].lower()
  if extension not in PHOTO_EXTENSIONS:
    _erreur(
      f"« {nom_origine} » : format non accepté. Formats acceptés : {', '.join(sorted(PHOTO_EXTENSIONS))}."
    )

  fichier.file.seek(0, 2)
  taille = fichier.file.tell()
  fichier.file.seek(0)
  if taille > PHOTO_TAILLE_MAX:
    _erreur(f"« {nom_origine} » : fichier trop lourd (maximum {PHOTO_TAILLE_MAX // (1024 * 1024)} Mo).")

  dossier = os.path.join(settings.UPLOAD_DIR, DOSSIER_PHOTOS)
  os.makedirs(dossier, exist_ok=True)
  nom_fichier = f"{nom_lisible(osc_nom, date_activite, numero)}.jpg"
  # Suffixe aléatoire : deux activités du même jour ne doivent pas s'écraser
  chemin_relatif = f"{DOSSIER_PHOTOS}/{uuid.uuid4().hex[:8]}_{nom_fichier}"
  chemin_absolu = os.path.join(settings.UPLOAD_DIR, chemin_relatif)

  try:
    with Image.open(fichier.file) as img:
      if img.width <= img.height:
        _erreur(
          f"« {nom_origine} » n'est pas au format paysage ({img.width}×{img.height}). "
          "Les photos doivent être plus larges que hautes."
        )
      if img.mode in ("RGBA", "LA", "P"):
        fond = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
          img = img.convert("RGBA")
        fond.paste(img, mask=img.split()[-1] if img.mode == "RGBA" else None)
        img = fond
      elif img.mode != "RGB":
        img = img.convert("RGB")
      img.thumbnail(PHOTO_DIMENSIONS_MAX, Image.Resampling.LANCZOS)
      img.save(chemin_absolu, "JPEG", optimize=True, quality=85)
  except HTTPException:
    if os.path.exists(chemin_absolu):
      os.remove(chemin_absolu)
    raise
  except Exception:
    if os.path.exists(chemin_absolu):
      os.remove(chemin_absolu)
    _erreur(f"« {nom_origine} » : image illisible ou endommagée.")

  return {"chemin": chemin_relatif, "nom_fichier": nom_fichier}
