from pathlib import Path
import os

from dotenv import load_dotenv
from sqlalchemy import (JSON, Boolean, Column, DateTime, ForeignKey, Integer, Numeric,
                        String, Text, UniqueConstraint, create_engine, event, func)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declarative_base, sessionmaker

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get('SUPPLIER_DATA_DIR') or ROOT / 'data').resolve()
(DATA / 'runtime').mkdir(parents=True, exist_ok=True)
load_dotenv(ROOT / '.env')
local_config = DATA / 'runtime/database.url'
DEFAULT_URL = local_config.read_text().strip() if local_config.exists() else f'sqlite:///{(DATA / "demo.sqlite3").as_posix()}'
URL = os.getenv('SUPPLIER_DATABASE_URL') or DEFAULT_URL
Base = declarative_base()
J = JSON().with_variant(JSONB(), 'postgresql')
money = Numeric(18, 4)


def make_engine(url):
    db = create_engine(url, pool_pre_ping=True)
    if db.dialect.name == 'sqlite':
        @event.listens_for(db, 'connect')
        def sqlite_settings(conn, record):
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute('PRAGMA busy_timeout=30000')
    return db


engine = make_engine(URL)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Row:
    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


class Category(Row, Base):
    __tablename__ = 'categories'
    name = Column(String, nullable=False, unique=True)
    key = Column(String, nullable=False, unique=True)
    aliases = Column(J, default=list)
    status = Column(String, default='pending', nullable=False)
    schema_version = Column(Integer, default=1, nullable=False)


class Attribute(Row, Base):
    __tablename__ = 'attribute_definitions'
    key = Column(String, unique=True, nullable=False)
    name = Column(String, nullable=False)
    dtype = Column(String, nullable=False)
    unit = Column(String)
    aliases = Column(J, default=list)


class Binding(Base):
    __tablename__ = 'category_attributes'
    category_id = Column(ForeignKey('categories.id'), primary_key=True)
    attribute_id = Column(ForeignKey('attribute_definitions.id'), primary_key=True)
    required = Column(Boolean, default=False)
    searchable = Column(Boolean, default=True)
    schema_version = Column(Integer, default=1)


class Supplier(Row, Base):
    __tablename__ = 'suppliers'
    identity = Column(String, nullable=False, unique=True)
    name = Column(String, nullable=False)
    inn = Column(String)
    city = Column(String)


class Document(Row, Base):
    __tablename__ = 'documents'
    filename = Column(String, nullable=False)
    file_hash = Column(String(64), unique=True, nullable=False)
    path = Column(String, nullable=False)
    supplier_id = Column(ForeignKey('suppliers.id'))
    date = Column(String)
    valid_until = Column(String)
    kind = Column(String)
    status = Column(String, default='queued', nullable=False)
    text = Column(Text)
    details = Column(J, default=dict)


class Job(Row, Base):
    __tablename__ = 'processing_jobs'
    document_id = Column(ForeignKey('documents.id'), unique=True, nullable=False)
    stage = Column(String, default='queued')
    progress = Column(Integer, default=0)
    attempts = Column(Integer, default=0)
    error = Column(String)
    finished_at = Column(DateTime)


class Product(Row, Base):
    __tablename__ = 'products'
    category_id = Column(ForeignKey('categories.id'), nullable=False)
    name = Column(String, nullable=False)
    brand = Column(String)
    model = Column(String)
    attrs = Column(J, default=dict, nullable=False)
    schema_version = Column(Integer, default=1)


class Offer(Row, Base):
    __tablename__ = 'offers'
    __table_args__ = (UniqueConstraint('document_id','line'),)
    document_id = Column(ForeignKey('documents.id'), nullable=False)
    product_id = Column(ForeignKey('products.id'), nullable=False)
    line = Column(Integer, nullable=False)
    price = Column(money)
    currency = Column(String)
    rate = Column(Numeric(18,8))
    price_rub = Column(Numeric(18,2), index=True)
    unit = Column(String)
    available = Column(Boolean)
    delivery_days = Column(Integer)
    status = Column(String, nullable=False)
    evidence = Column(Text)
    page = Column(Integer)
    raw = Column(J)


class Candidate(Row, Base):
    __tablename__ = 'attribute_candidates'
    product_id = Column(ForeignKey('products.id'), nullable=False)
    document_id = Column(ForeignKey('documents.id'), nullable=False)
    name = Column(String, nullable=False)
    value = Column(J)
    status = Column(String, default='pending')
    resolution = Column(String)


class Review(Row, Base):
    __tablename__ = 'review_queue'
    document_id = Column(ForeignKey('documents.id'), nullable=False)
    offer_id = Column(ForeignKey('offers.id'))
    reason = Column(Text, nullable=False)
    status = Column(String, default='pending')
    resolution = Column(J)


class Activity(Row, Base):
    __tablename__ = 'activity'
    message = Column(String, nullable=False)
    document_id = Column(ForeignKey('documents.id'))


class Notification(Row, Base):
    __tablename__ = 'notifications'
    kind = Column(String, nullable=False)
    message = Column(String, nullable=False)
    category_id = Column(ForeignKey('categories.id'))
    attribute_id = Column(ForeignKey('attribute_definitions.id'))
    document_id = Column(ForeignKey('documents.id'))
    status = Column(String, default='unread', nullable=False)
    details = Column(J, default=dict)


class Dataset(Base):
    __tablename__ = 'dataset_state'
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    seconds = Column(Numeric(12,3), default=0)
