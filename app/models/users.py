# app/models/user.py | User model definition
import json
from datetime import datetime
import bcrypt as _bcrypt
from sqlalchemy import Column, Text, DateTime
from sqlalchemy.event import listens_for
from sqlalchemy.sql import func
from sqlmodel import SQLModel, Field
from typing import Optional
from uuid import uuid4, UUID

class User(SQLModel, table=True):
  # Core fields
  # Use UUID primary key to avoid integer auto-increment reliance
  id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
  email: str = Field(max_length=255, unique=True, index=True, nullable=False)
  username: Optional[str] = Field(default=None, max_length=150, unique=True, index=True)

  # Password
  password: str = Field(max_length=255, nullable=False)

  # Personal info
  first_name: Optional[str] = Field(default=None, max_length=150)
  last_name: Optional[str] = Field(default=None, max_length=150)

  # Permission flags
  is_active: bool = Field(default=True)
  is_staff: bool = Field(default=False)
  is_superuser: bool = Field(default=False)
  is_redacteur: bool = Field(default=False)

  # Expert : anime les discussions des pôles listés (ids, JSON)
  is_expert: bool = Field(default=False)
  expert_poles: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

  # Bailleur : suit les pôles listés, en lecture seule (mêmes règles que
  # l'expert, sans droit d'animation)
  is_bailleur: bool = Field(default=False)
  bailleur_poles: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

  # CRASC rattaché (pour les admin CRASC = is_staff)
  crasc_id: Optional[int] = Field(default=None, foreign_key="crasc.id", nullable=True)

  # OSC rattachée (pour les représentants d'OSC)
  osc_id: Optional[int] = Field(default=None, foreign_key="osc.id", nullable=True, ondelete="SET NULL")

  # Timestamps
  date_joined: Optional[datetime] = Field(
      default_factory=datetime.utcnow,
      sa_column=Column(DateTime(timezone=True), server_default=func.now())
  )
  last_login: Optional[datetime] = Field(
      default=None,
      sa_column=Column(DateTime(timezone=True), nullable=True)
  )

  # Extra fields
  avatar: Optional[str] = Field(default=None, max_length=500)
  bio: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

  # Password reset
  reset_token: Optional[str] = Field(default=None, max_length=255, nullable=True)
  reset_token_expires: Optional[datetime] = Field(
      default=None,
      sa_column=Column(DateTime(timezone=True), nullable=True)
  )

  # ——— Additional methods ———

  def set_password(self, raw_password: str):
      """Hash and set the password"""
      password_bytes = raw_password.encode("utf-8")
      hashed = _bcrypt.hashpw(password_bytes, _bcrypt.gensalt())
      self.password = hashed.decode("utf-8")

  def check_password(self, raw_password: str) -> bool:
      """Verify a raw password against the stored hash"""
      return _bcrypt.checkpw(raw_password.encode("utf-8"), self.password.encode("utf-8"))

  @property
  def full_name(self) -> str:
      """Return 'First Last' or empty string"""
      return f"{self.first_name or ''} {self.last_name or ''}".strip()

  @property
  def expert_pole_ids(self) -> list:
      """Pôles animés par l'expert (vide pour les autres comptes)."""
      if not self.is_expert or not self.expert_poles:
          return []
      try:
          return [int(i) for i in json.loads(self.expert_poles)]
      except (ValueError, TypeError):
          return []

  def anime_le_pole(self, pole_id: Optional[int]) -> bool:
      """Vrai si le compte est expert de ce pôle."""
      return pole_id is not None and pole_id in self.expert_pole_ids

  @property
  def bailleur_pole_ids(self) -> list:
      """Pôles suivis par le bailleur (vide pour les autres comptes)."""
      if not self.is_bailleur or not self.bailleur_poles:
          return []
      try:
          return [int(i) for i in json.loads(self.bailleur_poles)]
      except (ValueError, TypeError):
          return []

  def suit_le_pole(self, pole_id: Optional[int]) -> bool:
      """Vrai si le compte est bailleur de ce pôle."""
      return pole_id is not None and pole_id in self.bailleur_pole_ids

  @property
  def is_authenticated(self) -> bool:
      """Always True for logged-in users (FastAPI compatibility)"""
      return True

  def has_perm(self, perm: str) -> bool:
      """Permission check — superusers have all perms"""
      return self.is_superuser

  def has_module_perms(self, app_label: str) -> bool:
      """Module-level permission check"""
      return self.is_superuser

  def get_username(self) -> str:
      """Return username or fallback to email"""
      return self.username or self.email

  def __str__(self) -> str:
      return self.get_username()

  # Optional: Nice representation in admin/logs
  def __repr__(self) -> str:
      return f"<User {self.id}: {self.get_username()} ({'active' if self.is_active else 'inactive'})>"


# ——— Unicité de l'email ———
# « Osc@Mail.ci », « osc@mail.ci » et « osc@mail.ci » (espace final) sont la
# même adresse : sans normalisation, chacune créait un compte distinct.

def normaliser_email(email: Optional[str]) -> str:
  """Forme canonique d'un email : sans espaces autour, en minuscules."""
  return (email or "").strip().lower()


def email_egal(email: Optional[str]):
  """Critère SQL « ce compte a cet email », insensible à la casse et aux espaces."""
  return func.lower(func.btrim(User.email)) == normaliser_email(email)


@listens_for(User, "before_insert")
@listens_for(User, "before_update")
def _normaliser_email_avant_ecriture(mapper, connection, target: User) -> None:
  # Quel que soit le chemin de création (inscription, admin, adhésion, script),
  # l'email est stocké sous sa forme canonique.
  if target.email:
    target.email = normaliser_email(target.email)