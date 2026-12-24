"""Customer duplicate detection and the administrator merge tool.

* Exact match (same normalised mobile) blocks saving.
* Probable match (similar name in the same city, or premises within 50 m) warns.
* Matches outside the caller's scope never reveal the other record's details.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.exceptions import AppException, ConflictException, NotFoundException
from app.core.geo import bounding_box, haversine_m, valid_coordinates
from app.core.scope import DataScope
from app.core.text_match import name_similarity, normalize_mobile, normalize_name
from app.models.customer import Customer
from app.models.user import User
from app.services.audit_service import AuditService

SIMILAR_NAME_THRESHOLD = 0.5  # warns only; one swapped letter in a short name scores ~0.58
GROUP_NAME_THRESHOLD = 0.6
# Review list size. More groups appear as the listed ones are merged.
MAX_GROUPS = 500
NEARBY_METRES = 50.0
MAX_CITY_CANDIDATES = 1000

_REASON_RANK = {"exact_mobile": 3, "nearby": 2, "similar_name": 1}


def _active(query):
    return query.where(Customer.archived_at.is_(None), Customer.merged_into_id.is_(None))


class DuplicateService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _owner_names(self, customers: list[Customer]) -> dict[UUID, str]:
        ids = {c.assigned_user_id for c in customers if c.assigned_user_id}
        if not ids:
            return {}
        rows = await self.session.execute(select(User.id, User.name).where(User.id.in_(ids)))
        return dict(rows.all())

    async def find(
        self,
        *,
        scope: DataScope,
        mobile: str | None = None,
        name: str | None = None,
        city: str | None = None,
        lat: float | None = None,
        lng: float | None = None,
        exclude_id: UUID | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Possible duplicates of the record being entered, strongest first."""
        found: dict[UUID, dict[str, Any]] = {}
        customers: dict[UUID, Customer] = {}

        def add(c: Customer, reason: str, score: float) -> None:
            if exclude_id is not None and c.id == exclude_id:
                return
            customers[c.id] = c
            entry = found.setdefault(c.id, {"reasons": [], "score": 0.0})
            if reason not in entry["reasons"]:
                entry["reasons"].append(reason)
            entry["score"] = max(entry["score"], score)

        normalized = normalize_mobile(mobile)
        if normalized:
            rows = await self.session.execute(
                _active(select(Customer)).where(Customer.normalized_mobile == normalized).limit(20)
            )
            for c in rows.scalars():
                add(c, "exact_mobile", 1.0)

        if name and city and len(normalize_name(name)) >= 3:
            rows = await self.session.execute(
                _active(select(Customer))
                .where(func.lower(Customer.city) == city.strip().lower())
                .limit(MAX_CITY_CANDIDATES)
            )
            for c in rows.scalars():
                sim = name_similarity(name, c.company_name)
                if sim >= SIMILAR_NAME_THRESHOLD:
                    add(c, "similar_name", round(sim, 2))

        if valid_coordinates(lat, lng):
            assert lat is not None and lng is not None
            min_lat, max_lat, min_lng, max_lng = bounding_box(lat, lng, NEARBY_METRES)
            rows = await self.session.execute(
                _active(select(Customer)).where(
                    Customer.latitude.between(min_lat, max_lat),
                    Customer.longitude.between(min_lng, max_lng),
                )
            )
            for c in rows.scalars():
                dist = haversine_m(lat, lng, c.latitude or 0, c.longitude or 0)
                if dist <= NEARBY_METRES:
                    add(c, "nearby", round(max(0.5, 1 - dist / 100), 2))

        owners = await self._owner_names(list(customers.values()))
        results: list[dict[str, Any]] = []
        for cid, entry in found.items():
            c = customers[cid]
            primary = max(entry["reasons"], key=lambda r: _REASON_RANK[r])
            visible = scope.can_access(owner_id=c.assigned_user_id, team_id=c.team_id)
            item: dict[str, Any] = {
                "match": primary,
                "reasons": sorted(entry["reasons"], key=lambda r: -_REASON_RANK[r]),
                "score": entry["score"],
                "blocking": "exact_mobile" in entry["reasons"],
                "visible": visible,
            }
            if visible:
                item.update(
                    customer_id=str(c.id),
                    company_name=c.company_name,
                    city=c.city,
                    contact_person=c.contact_person,
                    assigned_user_name=owners.get(c.assigned_user_id)
                    if c.assigned_user_id
                    else None,
                )
            else:
                item["message"] = "Already registered in another team. Ask your supervisor."
            results.append(item)
        results.sort(key=lambda r: (-_REASON_RANK[r["match"]], -r["score"]))
        return results[:limit]

    async def assert_not_duplicate(
        self, *, scope: DataScope, mobile: str, exclude_id: UUID | None = None
    ) -> None:
        """Exact mobile duplicates block the save (409 CUSTOMER_DUPLICATE)."""
        matches = [
            m
            for m in await self.find(scope=scope, mobile=mobile, exclude_id=exclude_id)
            if m["blocking"]
        ]
        if not matches:
            return
        m = matches[0]
        if m["visible"]:
            owner = (
                f", assigned to {m['assigned_user_name']}" if m.get("assigned_user_name") else ""
            )
            message = f"Already exists: {m['company_name']}{owner}."
        else:
            message = (
                "This mobile number is already registered in another team. Ask your supervisor."
            )
        raise ConflictException(message, code="CUSTOMER_DUPLICATE", details={"duplicate": m})

    async def groups(self, *, limit: int = MAX_GROUPS) -> list[dict[str, Any]]:
        """Existing duplicates for administrator review, always in the same order so they can be
        shown page by page. Nothing is merged automatically."""
        groups: list[dict[str, Any]] = []
        seen_pairs: set[frozenset[UUID]] = set()

        dup_mobiles = (
            (
                await self.session.execute(
                    _active(select(Customer.normalized_mobile))
                    .where(Customer.normalized_mobile.is_not(None))
                    .group_by(Customer.normalized_mobile)
                    .having(func.count(Customer.id) > 1)
                    .order_by(Customer.normalized_mobile)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        for mobile in dup_mobiles:
            rows = (
                (
                    await self.session.execute(
                        _active(select(Customer))
                        .where(Customer.normalized_mobile == mobile)
                        .order_by(Customer.created_at, Customer.id)
                    )
                )
                .scalars()
                .all()
            )
            groups.append({"reason": "exact_mobile", "customers": list(rows)})
            ids = [c.id for c in rows]
            seen_pairs.update(frozenset((a, b)) for a in ids for b in ids if a != b)

        all_rows = (
            (
                await self.session.execute(
                    _active(select(Customer))
                    .order_by(Customer.city, Customer.created_at, Customer.id)
                    .limit(5000)
                )
            )
            .scalars()
            .all()
        )
        by_city: dict[str, list[Customer]] = {}
        for c in all_rows:
            by_city.setdefault(c.city.strip().lower(), []).append(c)
        for members in by_city.values():
            for i, a in enumerate(members):
                for b in members[i + 1 :]:
                    pair = frozenset((a.id, b.id))
                    if pair in seen_pairs:
                        continue
                    if name_similarity(a.company_name, b.company_name) >= GROUP_NAME_THRESHOLD:
                        seen_pairs.add(pair)
                        groups.append({"reason": "similar_name", "customers": [a, b]})
                if len(groups) >= limit:
                    return groups[:limit]
        return groups[:limit]

    async def merge(self, *, source_id: UUID, target_id: UUID, actor: User) -> Customer:
        """Move every record of ``source`` to ``target`` and archive ``source`` (admin only)."""
        if source_id == target_id:
            raise AppException("Choose two different customers", code="MERGE_SAME_RECORD")
        source = await self.session.get(Customer, source_id)
        target = await self.session.get(Customer, target_id)
        if source is None or target is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        if source.merged_into_id is not None:
            raise ConflictException("This customer was already merged", code="ALREADY_MERGED")
        if target.archived_at is not None or target.merged_into_id is not None:
            raise ConflictException(
                "Merge into an active customer, not an archived one", code="MERGE_TARGET_ARCHIVED"
            )

        from app.models.billing import Invoice, Payment
        from app.models.complaint import Complaint
        from app.models.lead import SampleTrial
        from app.models.tracking import GeofenceEvent
        from app.models.visit import FollowUp, Visit

        moved: dict[str, int] = {}
        for label, model in (
            ("visits", Visit),
            ("follow_ups", FollowUp),
            ("invoices", Invoice),
            ("payments", Payment),
            ("complaints", Complaint),
            ("sample_trials", SampleTrial),
            ("geofence_events", GeofenceEvent),
        ):
            result = await self.session.execute(
                update(model)
                .where(model.customer_id == source.id)
                .values(customer_id=target.id)
                .execution_options(synchronize_session=False)
            )
            moved[label] = result.rowcount or 0

        filled: dict[str, Any] = {}
        for field in ("whatsapp", "email", "latitude", "longitude", "geofence_radius_m"):
            if getattr(target, field) is None and getattr(source, field) is not None:
                setattr(target, field, getattr(source, field))
                filled[field] = str(getattr(source, field))

        source.archived_at = utcnow()
        source.merged_into_id = target.id
        await AuditService(self.session).record(
            action="CUSTOMER_MERGED",
            entity_type="customer",
            entity_id=str(target.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"merged_customer_id": str(source.id), "company_name": source.company_name},
            new_values={"moved": moved, "filled_fields": filled},
        )
        # The archived record's own history says where it went.
        await AuditService(self.session).record(
            action="CUSTOMER_MERGED_AWAY",
            entity_type="customer",
            entity_id=str(source.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"merged_into_id": str(target.id), "company_name": target.company_name},
        )
        await self.session.commit()
        await self.session.refresh(target)
        return target
