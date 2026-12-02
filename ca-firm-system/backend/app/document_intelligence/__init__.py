"""Document categories, category verification and cross-module sharing."""

from app.document_intelligence.categories import (
    ACCOUNTING_CATEGORIES,
    ALL_CATEGORIES,
    AUDIT_CATEGORIES,
    TAXATION_CATEGORIES,
    get_categories_for_module,
    is_valid_category_for_module,
    normalize_category_for_module,
)
from app.document_intelligence.classifier import ClassificationVerification, verify_category
from app.document_intelligence.service import share_document_with_module

__all__ = [
    "ACCOUNTING_CATEGORIES",
    "ALL_CATEGORIES",
    "AUDIT_CATEGORIES",
    "ClassificationVerification",
    "TAXATION_CATEGORIES",
    "get_categories_for_module",
    "is_valid_category_for_module",
    "normalize_category_for_module",
    "share_document_with_module",
    "verify_category",
]
