import os
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from src.models import Base

# Determine database path
data_dir = os.environ.get("UNLIM_CLOUT_DATA_DIR")
if data_dir:
    os.makedirs(data_dir, exist_ok=True)
    DB_PATH = os.path.join(data_dir, "cloud_storage.db")
else:
    DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "cloud_storage.db")
SQLALCHEMY_DATABASE_URL = f"sqlite:///{DB_PATH}"

# Connect args required for SQLite
engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def init_db(bind=None):
    bind = bind or engine
    Base.metadata.create_all(bind=bind)
    # Additive, repeatable upgrade for existing catalogs. NULL means active.
    with bind.begin() as connection:
        for table in ("folders", "files"):
            columns = {column["name"] for column in inspect(connection).get_columns(table)}
            for name, sql_type in (("trashed_at", "DATETIME"), ("trash_batch_id", "VARCHAR")):
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
