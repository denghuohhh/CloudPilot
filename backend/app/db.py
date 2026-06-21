from sqlmodel import SQLModel, Session, create_engine, select
from hashlib import sha256
from .config import settings
from .models import User

engine = create_engine(f"sqlite:///{settings.db}", connect_args={"check_same_thread": False})

def hash_password(raw: str) -> str:
    return sha256(raw.encode("utf-8")).hexdigest()

def verify_password(raw: str, hashed: str) -> bool:
    return hash_password(raw) == hashed

def init_db():
    SQLModel.metadata.create_all(engine)
    ensure_user_columns()
    with Session(engine) as session:
        existing = session.exec(select(User).where(User.username == settings.admin_user)).first()
        if not existing:
            session.add(User(
                username=settings.admin_user,
                password_hash=hash_password(settings.admin_password),
                is_admin=True
            ))
            session.commit()

def ensure_user_columns():
    with engine.begin() as conn:
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(user)").fetchall()}
        if "avatar" not in columns:
            conn.exec_driver_sql("ALTER TABLE user ADD COLUMN avatar VARCHAR DEFAULT ''")
        if "updated_at" not in columns:
            conn.exec_driver_sql("ALTER TABLE user ADD COLUMN updated_at DATETIME")

def get_session():
    with Session(engine) as session:
        yield session
