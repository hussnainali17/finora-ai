"""Cross-module document sharing.

A document is uploaded and extracted once (``services/documents.py`` and
``agents/intake_agent/service.py``); this lets another module (for example Taxation) reference it
without duplicating the file or its OCR.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.models import Document, DocumentModuleReference
from app.services.audit import record_audit
from app.services.authz import Principal, require_permission


async def share_document_with_module(
    session: AsyncSession,
    principal: Principal,
    client_id: uuid.UUID,
    period_id: uuid.UUID,
    document_id: uuid.UUID,
    *,
    target_module: str,
    target_category: str | None = None,
    notes: str | None = None,
) -> DocumentModuleReference:
    """Allows an already uploaded and extracted document (e.g. Sales Invoice)
    to be referenced by another module (e.g. Taxation) without duplicating the file or OCR.
    """
    require_permission(principal, "document:upload")
    doc = await session.get(Document, document_id)
    if (
        doc is None
        or doc.client_id != client_id
        or doc.period_id != period_id
        or doc.firm_id != principal.firm_id
    ):
        raise NotFoundError("Document not found")

    target_mod = target_module.lower().strip()
    cat = target_category or doc.category

    # Check if reference already exists
    existing = await session.scalar(
        select(DocumentModuleReference).where(
            DocumentModuleReference.document_id == document_id,
            DocumentModuleReference.module == target_mod,
        )
    )
    if existing:
        existing.module_category = cat
        existing.status = "active"
        if notes:
            existing.notes = notes
        existing.updated_at = datetime.now(UTC)
        await session.commit()
        return existing

    ref = DocumentModuleReference(
        id=uuid.uuid4(),
        firm_id=principal.firm_id,
        client_id=client_id,
        period_id=period_id,
        document_id=document_id,
        module=target_mod,
        module_category=cat,
        is_primary=False,
        status="active",
        notes=notes,
        shared_by=principal.user_id,
    )
    session.add(ref)
    record_audit(
        session,
        action="document.shared_with_module",
        actor=principal,
        target_type="document",
        target_id=document_id,
        client_id=client_id,
        metadata={"target_module": target_mod, "category": cat, "period_id": str(period_id)},
    )
    await session.commit()
    await session.refresh(ref)
    return ref
