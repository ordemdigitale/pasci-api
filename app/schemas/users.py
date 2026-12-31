# app/schemas/user.py | SQLModel schemas for User
# schemas/user.py
from typing import List, Optional
from datetime import datetime
from pydantic import BaseModel
from uuid import UUID

class UserCreate(BaseModel):
  email: str
  username: Optional[str] = None
  password: str
  first_name: Optional[str] = None
  last_name: Optional[str] = None

  def password_validator(self) -> None:
    if len(self.password) < 8:
      raise ValueError("Password must be at least 8 characters long")


class CrascAdminCreate(BaseModel):
  """Schema pour créer l'admin d'un CRASC."""
  email: str
  username: Optional[str] = None
  password: str
  first_name: Optional[str] = None
  last_name: Optional[str] = None


class OscUserCreate(BaseModel):
  """Schema pour créer le compte utilisateur d'une OSC."""
  email: str
  username: Optional[str] = None
  password: Optional[str] = None  # Généré automatiquement si absent
  first_name: Optional[str] = None
  last_name: Optional[str] = None


class UserUpdate(BaseModel):
  email: Optional[str] = None
  username: Optional[str] = None
  first_name: Optional[str] = None
  last_name: Optional[str] = None
  avatar: Optional[str] = None
  bio: Optional[str] = None


class UserRead(BaseModel):
  id: UUID
  email: str
  username: Optional[str]
  first_name: Optional[str]
  last_name: Optional[str]
  is_active: bool
  is_staff: bool
  is_superuser: bool
  is_redacteur: bool
  is_expert: bool = False
  expert_pole_ids: List[int] = []
  is_bailleur: bool = False
  bailleur_pole_ids: List[int] = []
  crasc_id: Optional[int]
  osc_id: Optional[int] = None
  date_joined: datetime
  last_login: Optional[datetime]
  avatar: Optional[str]
  bio: Optional[str]

  class Config:
        from_attributes = True  # Replaces orm_mode = True


class UserLogin(BaseModel):
   email: str
   password: str


class Token(BaseModel):
    access_token: str
    token_type: str


class ChangePassword(BaseModel):
  old_password: str
  new_password: str

  def validate_password(self) -> None:
    if len(self.new_password) < 8:
      raise ValueError("Password must be at least 8 characters long")


class UserUpdateAdmin(BaseModel):
  """Schema for admin to update any user"""
  email: Optional[str] = None
  username: Optional[str] = None
  first_name: Optional[str] = None
  last_name: Optional[str] = None
  is_active: Optional[bool] = None
  is_staff: Optional[bool] = None
  is_superuser: Optional[bool] = None
  is_redacteur: Optional[bool] = None
  is_expert: Optional[bool] = None
  expert_pole_ids: Optional[List[int]] = None
  is_bailleur: Optional[bool] = None
  bailleur_pole_ids: Optional[List[int]] = None
  crasc_id: Optional[int] = None
  osc_id: Optional[int] = None
  avatar: Optional[str] = None
  bio: Optional[str] = None