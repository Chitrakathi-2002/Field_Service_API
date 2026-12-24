from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_today, utcnow
from app.core.exceptions import (
    AppException,
    ConflictException,
    ForbiddenException,
    NotFoundException,
)
from app.core.scope import DataScope, resolve_scope
from app.core.text_match import normalize_mobile
from app.models.customer import Customer, CustomerSegment
from app.models.lead import Lead, LeadStatus, SampleTrial
from app.models.user import User, UserRole, UserStatus
from app.models.visit import FollowUp, FollowUpStatus, Visit, VisitStatus
from app.repositories.field_ops_repository import FieldOpsRepository
from app.repositories.user_repository import UserRepository
from app.schemas.field_ops import (
    CustomerCreate,
    CustomerSummary,
    CustomerUpdate,
    FollowUpComplete,
    FollowUpCreate,
    FollowUpSummary,
    LeadCreate,
    LeadSummary,
    LeadUpdate,
    ProductSummary,
    SampleTrialCreate,
    SampleTrialSummary,
    VisitCreate,
    VisitStatusUpdate,
    VisitSummary,
)
from app.services.audit_service import AuditService
from app.services.duplicate_service import DuplicateService
from app.services.lead_scoring_service import LeadScoringService
from app.services.name_lookup import attach_names
from app.services.notices import Notices


class FieldOpsService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = FieldOpsRepository(session)
        self.user_repo = UserRepository(session)
        self.audit = AuditService(session)

    async def _scope(self, actor: User) -> DataScope:
        return await resolve_scope(self.session, actor)

    async def _assert_record_access(
        self, *, actor: User, owner_id: UUID | None, team_id: UUID | None, extra=()
    ) -> DataScope:
        scope = await self._scope(actor)
        scope.assert_access(owner_id=owner_id, team_id=team_id, extra_owner_ids=tuple(extra))
        return scope

    async def _resolve_assignee(self, *, scope: DataScope, user_id: UUID) -> User:
        """A record may be assigned only to an active, non-admin user inside the actor's scope."""
        assignee = await self.user_repo.get_by_id(user_id)
        if assignee is None:
            raise NotFoundException("Assigned user not found", code="USER_NOT_FOUND")
        if not assignee.is_active or assignee.status != UserStatus.ACTIVE:
            raise AppException("Assigned user is not active", code="USER_NOT_ACTIVE")
        if assignee.role == UserRole.SALES_ADMINISTRATOR:
            raise AppException(
                "Records must be assigned to a supervisor or executive", code="INVALID_ASSIGNEE"
            )
        if scope.is_admin:
            return assignee
        if scope.is_supervisor and (
            assignee.id == scope.user_id or assignee.team_id in scope.team_ids
        ):
            return assignee
        if scope.is_executive and assignee.id == scope.user_id:
            return assignee
        raise ForbiddenException(
            "You can only assign work within your own team", code="ASSIGNEE_OUT_OF_SCOPE"
        )

    async def list_products(self) -> list[ProductSummary]:
        return [ProductSummary.model_validate(p) for p in await self.repo.list_products()]

    async def list_customers(
        self,
        *,
        actor: User,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        segment: CustomerSegment | None = None,
        status: str | None = None,
        include_archived: bool = False,
        archived: bool = False,
    ) -> tuple[list[CustomerSummary], int]:
        items, total = await self.repo.list_customers(
            include_archived=include_archived,
            archived=archived,
            scope=await self._scope(actor),
            page=page,
            page_size=page_size,
            search=search,
            segment=segment,
            status=status,
        )
        summaries = [CustomerSummary.model_validate(c) for c in items]
        return await attach_names(self.session, summaries), total

    async def _customer_summary(self, customer: Customer) -> CustomerSummary:
        summary = CustomerSummary.model_validate(customer)
        return (await attach_names(self.session, [summary]))[0]

    async def _lead_summary(self, lead: Lead) -> LeadSummary:
        return (await attach_names(self.session, [LeadSummary.model_validate(lead)]))[0]

    async def _load_customer(self, customer_id: UUID, actor: User) -> tuple[Customer, DataScope]:
        customer = await self.repo.get_customer(customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        scope = await self._assert_record_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )
        return customer, scope

    async def get_customer(self, *, customer_id: UUID, actor: User) -> CustomerSummary:
        customer, _ = await self._load_customer(customer_id, actor)
        return await self._customer_summary(customer)

    async def create_customer(self, *, payload: CustomerCreate, actor: User) -> CustomerSummary:
        scope = await self._scope(actor)
        # Exact duplicates (same mobile) are blocked; probable ones were shown to the user.
        await DuplicateService(self.session).assert_not_duplicate(
            scope=scope, mobile=payload.mobile
        )
        if (payload.latitude is None) != (payload.longitude is None):
            raise AppException("Give both latitude and longitude", code="INVALID_COORDINATES")
        if payload.geofence_radius_m is not None and scope.is_executive:
            raise ForbiddenException(
                "Only supervisors and administrators can change the arrival radius",
                code="RADIUS_FORBIDDEN",
            )
        assigned_id = actor.id
        team_id = actor.team_id
        if payload.assigned_user_id is not None and payload.assigned_user_id != actor.id:
            assignee = await self._resolve_assignee(scope=scope, user_id=payload.assigned_user_id)
            assigned_id = assignee.id
            team_id = assignee.team_id

        customer = Customer(
            company_name=payload.company_name.strip(),
            contact_person=payload.contact_person.strip(),
            mobile=payload.mobile.strip(),
            whatsapp=payload.whatsapp,
            email=str(payload.email) if payload.email else None,
            segment=payload.segment,
            location=payload.location.strip(),
            city=payload.city.strip(),
            territory_id=payload.territory_id or actor.territory_id,
            team_id=team_id,
            assigned_user_id=assigned_id,
            risk_category=payload.risk_category,
            estimated_monthly_consumption=payload.estimated_monthly_consumption,
            consumption_unit=payload.consumption_unit,
            product_interest=payload.product_interest,
            normalized_mobile=normalize_mobile(payload.mobile),
            latitude=payload.latitude,
            longitude=payload.longitude,
            geofence_radius_m=payload.geofence_radius_m,
        )
        self.session.add(customer)
        await self.session.flush()
        new_values: dict[str, Any] = {
            "company_name": customer.company_name,
            "assigned_user_id": str(assigned_id),
        }
        if customer.latitude is not None:
            new_values["location"] = f"{customer.latitude:.6f},{customer.longitude:.6f}"
        if payload.acknowledged_duplicate_ids:
            new_values["acknowledged_duplicates"] = [
                str(i) for i in payload.acknowledged_duplicate_ids
            ]
        await self.audit.record(
            action="CUSTOMER_CREATED",
            entity_type="customer",
            entity_id=str(customer.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values=new_values,
        )
        if payload.acknowledged_duplicate_ids:
            await self.audit.record(
                action="CUSTOMER_DUPLICATE_OVERRIDDEN",
                entity_type="customer",
                entity_id=str(customer.id),
                actor_user_id=actor.id,
                actor_role=actor.role.value,
                new_values={"different_from": new_values["acknowledged_duplicates"]},
            )
        await Notices(self.session).customer_assigned(customer, actor)
        await self.session.commit()
        return await self._customer_summary(customer)

    async def update_customer(
        self, *, customer_id: UUID, payload: CustomerUpdate, actor: User
    ) -> CustomerSummary:
        customer, scope = await self._load_customer(customer_id, actor)
        if customer.archived_at is not None:
            raise ConflictException("Restore the customer before editing", code="CUSTOMER_ARCHIVED")

        changes = payload.model_dump(exclude_unset=True)
        old_values: dict = {}
        new_values: dict = {}

        if "mobile" in changes and changes["mobile"] is not None:
            normalized = normalize_mobile(changes["mobile"])
            if normalized != customer.normalized_mobile:
                await DuplicateService(self.session).assert_not_duplicate(
                    scope=scope, mobile=changes["mobile"], exclude_id=customer.id
                )
                customer.normalized_mobile = normalized
        if "geofence_radius_m" in changes and scope.is_executive:
            raise ForbiddenException(
                "Only supervisors and administrators can change the arrival radius",
                code="RADIUS_FORBIDDEN",
            )
        if "latitude" in changes or "longitude" in changes:
            lat = changes.get("latitude", customer.latitude)
            lng = changes.get("longitude", customer.longitude)
            if (lat is None) != (lng is None):
                raise AppException("Give both latitude and longitude", code="INVALID_COORDINATES")
            if (
                scope.is_executive
                and customer.latitude is not None
                and (lat != customer.latitude or lng != customer.longitude)
            ):
                raise ForbiddenException(
                    "The location is already set. Ask your supervisor to change it.",
                    code="COORDINATES_LOCKED",
                )

        new_owner = changes.pop("assigned_user_id", None)
        if new_owner is not None and new_owner != customer.assigned_user_id:
            if scope.is_executive:
                raise ForbiddenException(
                    "Only supervisors and administrators can reassign customers",
                    code="REASSIGN_FORBIDDEN",
                )
            assignee = await self._resolve_assignee(scope=scope, user_id=new_owner)
            old_values["assigned_user_id"] = str(customer.assigned_user_id)
            old_values["team_id"] = str(customer.team_id)
            customer.assigned_user_id = assignee.id
            # Visibility follows the owner: the customer moves to the new owner's team.
            customer.team_id = assignee.team_id
            new_values["assigned_user_id"] = str(assignee.id)
            new_values["team_id"] = str(assignee.team_id)

        for field, value in changes.items():
            current = getattr(customer, field)
            value = str(value) if field == "email" and value is not None else value
            if current != value:
                old_values[field] = None if current is None else str(current)
                new_values[field] = None if value is None else str(value)
                setattr(customer, field, value)

        if new_values:
            await self.audit.record(
                action="CUSTOMER_UPDATED",
                entity_type="customer",
                entity_id=str(customer.id),
                actor_user_id=actor.id,
                actor_role=actor.role.value,
                old_values=old_values,
                new_values=new_values,
            )
        if "assigned_user_id" in new_values:
            await Notices(self.session).customer_assigned(customer, actor)
        await self.session.commit()
        return await self._customer_summary(customer)

    async def archive_customer(self, *, customer_id: UUID, actor: User) -> CustomerSummary:
        customer, _ = await self._load_customer(customer_id, actor)
        if customer.archived_at is None:
            customer.archived_at = utcnow()
            await self.audit.record(
                action="CUSTOMER_ARCHIVED",
                entity_type="customer",
                entity_id=str(customer.id),
                actor_user_id=actor.id,
                actor_role=actor.role.value,
            )
            await self.session.commit()
        return await self._customer_summary(customer)

    async def restore_customer(self, *, customer_id: UUID, actor: User) -> CustomerSummary:
        customer, scope = await self._load_customer(customer_id, actor)
        if scope.is_executive:
            raise ForbiddenException(
                "Ask your supervisor to restore an archived customer", code="RESTORE_FORBIDDEN"
            )
        if customer.archived_at is not None:
            customer.archived_at = None
            await self.audit.record(
                action="CUSTOMER_RESTORED",
                entity_type="customer",
                entity_id=str(customer.id),
                actor_user_id=actor.id,
                actor_role=actor.role.value,
            )
            await self.session.commit()
        return await self._customer_summary(customer)

    async def delete_customer(self, *, customer_id: UUID, actor: User) -> bool:
        """Non-admins archive (reversible). Administrators may permanently delete only customers
        with no invoices, payments or complaints. Returns True if permanently deleted."""
        customer, scope = await self._load_customer(customer_id, actor)
        if not scope.is_admin:
            await self.archive_customer(customer_id=customer_id, actor=actor)
            return False
        if await self.repo.customer_has_financial_records(customer.id):
            raise ConflictException(
                "This customer has invoices, payments or complaints and cannot be deleted. "
                "Archive it instead.",
                code="CUSTOMER_HAS_RECORDS",
            )
        await self.audit.record(
            action="CUSTOMER_DELETED",
            entity_type="customer",
            entity_id=str(customer.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"company_name": customer.company_name},
        )
        await self.session.delete(customer)
        await self.session.commit()
        return True

    async def list_visits(
        self,
        *,
        actor: User,
        visit_date: date | None = None,
        customer_id: UUID | None = None,
        status: VisitStatus | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[VisitSummary], int]:
        items, total = await self.repo.list_visits(
            scope=await self._scope(actor),
            visit_date=visit_date,
            customer_id=customer_id,
            status=status,
            search=search,
            page=page,
            page_size=page_size,
        )
        summaries = [VisitSummary.model_validate(v) for v in items]
        return await attach_names(self.session, summaries), total

    async def create_visit(self, *, payload: VisitCreate, actor: User) -> VisitSummary:
        customer = await self.repo.get_customer(payload.customer_id)
        if customer is None:
            raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
        if customer.archived_at is not None:
            raise ConflictException(
                "This customer is archived. Restore it first.", code="CUSTOMER_ARCHIVED"
            )
        await self._assert_record_access(
            actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
        )
        from app.services.settings_service import load_settings
        from app.services.tracking_service import TrackingService, verify_visit

        settings = await load_settings(self.session)
        lat = float(payload.location_lat) if payload.location_lat is not None else None
        lng = float(payload.location_lng) if payload.location_lng is not None else None
        verification, distance = verify_visit(
            customer=customer,
            lat=lat,
            lng=lng,
            accuracy_m=payload.location_accuracy_m,
            is_mocked=payload.is_mocked,
            settings=settings,
        )

        visit = Visit(
            customer_id=customer.id,
            user_id=actor.id,
            team_id=actor.team_id or customer.team_id,
            visit_date=payload.visit_date,
            visit_time=payload.visit_time,
            location_lat=payload.location_lat,
            location_lng=payload.location_lng,
            visit_purpose=payload.visit_purpose.strip(),
            meeting_person=payload.meeting_person,
            discussion_summary=payload.discussion_summary,
            order_expected=payload.order_expected,
            issues_raised=payload.issues_raised,
            issue_description=payload.issue_description,
            status=payload.status,
            location_accuracy_m=payload.location_accuracy_m,
            is_mocked=payload.is_mocked,
            distance_from_customer_m=distance,
            verification_status=verification,
            geofence_verified=verification == "verified",
            check_in_at=utcnow() if lat is not None else None,
        )
        self.session.add(visit)
        await self.session.flush()
        event = await TrackingService(self.session).active_event_for_visit(
            user_id=actor.id, customer_id=customer.id, day=payload.visit_date
        )
        if event is not None:
            event.visit_id = visit.id
        await self.audit.record(
            action="VISIT_CREATED",
            entity_type="visit",
            entity_id=str(visit.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={
                "customer_id": str(customer.id),
                "verification_status": verification,
                "distance_m": distance,
            },
        )
        await self.session.commit()
        return VisitSummary.model_validate(visit)

    async def update_visit_status(
        self, *, visit_id: UUID, payload: VisitStatusUpdate, actor: User
    ) -> VisitSummary:
        visit = await self.repo.get_visit(visit_id)
        if visit is None:
            raise NotFoundException("Visit not found", code="VISIT_NOT_FOUND")
        await self._assert_record_access(actor=actor, owner_id=visit.user_id, team_id=visit.team_id)
        old_status = visit.status.value
        visit.status = payload.status
        if payload.discussion_summary is not None:
            visit.discussion_summary = payload.discussion_summary
        if payload.status.value == "completed" and visit.check_out_at is None:
            visit.check_out_at = utcnow()
        await self.audit.record(
            action="VISIT_STATUS_UPDATED",
            entity_type="visit",
            entity_id=str(visit.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"status": old_status},
            new_values={"status": payload.status.value},
        )
        await self.session.commit()
        return VisitSummary.model_validate(visit)

    async def list_follow_ups(
        self,
        *,
        actor: User,
        customer_id: UUID | None = None,
        lead_id: UUID | None = None,
        due: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[FollowUpSummary], int]:
        items, total = await self.repo.list_follow_ups(
            scope=await self._scope(actor),
            customer_id=customer_id,
            lead_id=lead_id,
            due=due,
            today=business_today(),
            page=page,
            page_size=page_size,
        )
        return [FollowUpSummary.model_validate(f) for f in items], total

    async def create_follow_up(self, *, payload: FollowUpCreate, actor: User) -> FollowUpSummary:
        lead: Lead | None = None
        customer: Customer | None = None
        if payload.lead_id is not None:
            lead = await self.repo.get_lead(payload.lead_id)
            if lead is None:
                raise NotFoundException("Lead not found", code="LEAD_NOT_FOUND")
            scope = await self._assert_record_access(
                actor=actor, owner_id=lead.user_id, team_id=lead.team_id
            )
            team_id = lead.team_id
        else:
            assert payload.customer_id is not None
            customer = await self.repo.get_customer(payload.customer_id)
            if customer is None:
                raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
            if customer.archived_at is not None:
                raise ConflictException(
                    "This customer is archived. Restore it first.", code="CUSTOMER_ARCHIVED"
                )
            scope = await self._assert_record_access(
                actor=actor, owner_id=customer.assigned_user_id, team_id=customer.team_id
            )
            team_id = customer.team_id
        assignee_id = actor.id
        if payload.assigned_to_user_id is not None and payload.assigned_to_user_id != actor.id:
            assignee_id = (
                await self._resolve_assignee(scope=scope, user_id=payload.assigned_to_user_id)
            ).id
        follow_up = FollowUp(
            customer_id=customer.id if customer else None,
            lead_id=lead.id if lead else None,
            user_id=actor.id,
            assigned_to_user_id=assignee_id,
            team_id=actor.team_id or team_id,
            follow_up_type=payload.follow_up_type,
            scheduled_date=payload.scheduled_date,
            scheduled_time=payload.scheduled_time,
            reminder_enabled=payload.reminder_enabled,
            reminder_offset_minutes=payload.reminder_offset_minutes,
            notify_via=",".join(payload.notify_via),
            objective=payload.objective.strip(),
            key_points=payload.key_points,
        )
        self.session.add(follow_up)
        await self.session.flush()
        await self.audit.record(
            action="FOLLOW_UP_CREATED",
            entity_type="follow_up",
            entity_id=str(follow_up.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={
                "customer_id": str(follow_up.customer_id) if follow_up.customer_id else None,
                "lead_id": str(follow_up.lead_id) if follow_up.lead_id else None,
                "scheduled_date": follow_up.scheduled_date.isoformat(),
            },
        )
        if lead is not None:
            lead.last_activity_at = utcnow()
            await LeadScoringService(self.session).recompute([lead.id])
        await self.session.commit()
        return FollowUpSummary.model_validate(follow_up)

    async def complete_follow_up(
        self, *, follow_up_id: UUID, payload: FollowUpComplete, actor: User
    ) -> FollowUpSummary:
        follow_up = await self.session.get(FollowUp, follow_up_id)
        if follow_up is None:
            raise NotFoundException("Follow-up not found", code="FOLLOW_UP_NOT_FOUND")
        await self._assert_record_access(
            actor=actor,
            owner_id=follow_up.user_id,
            team_id=follow_up.team_id,
            extra=(follow_up.assigned_to_user_id,),
        )
        if follow_up.status != FollowUpStatus.SCHEDULED:
            raise ConflictException("This follow-up is already closed", code="FOLLOW_UP_CLOSED")
        follow_up.status = FollowUpStatus.DONE
        follow_up.completed_at = utcnow()
        follow_up.outcome = payload.outcome
        await self.audit.record(
            action="FOLLOW_UP_COMPLETED",
            entity_type="follow_up",
            entity_id=str(follow_up.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"outcome": payload.outcome},
        )
        if follow_up.lead_id is not None:
            lead = await self.repo.get_lead(follow_up.lead_id)
            if lead is not None:
                lead.last_activity_at = utcnow()
                await LeadScoringService(self.session).recompute([lead.id])
        await self.session.commit()
        return FollowUpSummary.model_validate(follow_up)

    async def list_leads(
        self,
        *,
        actor: User,
        status: LeadStatus | None = None,
        band: str | None = None,
        search: str | None = None,
        sort: str = "created",
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[LeadSummary], int]:
        items, total = await self.repo.list_leads(
            scope=await self._scope(actor),
            status=status,
            band=band,
            search=search,
            sort=sort,
            page=page,
            page_size=page_size,
        )
        summaries = [LeadSummary.model_validate(item) for item in items]
        return await attach_names(self.session, summaries), total

    async def create_lead(self, *, payload: LeadCreate, actor: User) -> LeadSummary:
        owner = actor
        if payload.assigned_user_id is not None and payload.assigned_user_id != actor.id:
            owner = await self._resolve_assignee(
                scope=await self._scope(actor), user_id=payload.assigned_user_id
            )
        lead = Lead(
            company_name=payload.company_name.strip(),
            contact_person=payload.contact_person.strip(),
            phone=payload.phone.strip(),
            segment=payload.segment,
            territory_id=payload.territory_id or actor.territory_id,
            team_id=owner.team_id,
            user_id=owner.id,
            estimated_monthly_consumption=payload.estimated_monthly_consumption,
            consumption_unit=payload.consumption_unit,
            deal_value=payload.deal_value,
            notes=payload.notes,
            status=payload.status,
            source=payload.source.strip().lower() if payload.source else None,
            expected_close_date=payload.expected_close_date,
            stage_changed_at=utcnow(),
            last_activity_at=utcnow(),
        )
        self.session.add(lead)
        await self.session.flush()
        await self.audit.record(
            action="LEAD_CREATED",
            entity_type="lead",
            entity_id=str(lead.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={
                "company_name": lead.company_name,
                "status": lead.status.value,
                "assigned_user_id": str(owner.id),
            },
        )
        await Notices(self.session).lead_assigned(lead, actor)
        await LeadScoringService(self.session).recompute([lead.id])
        await self.session.commit()
        return await self._lead_summary(lead)

    async def update_lead(self, *, lead_id: UUID, payload: LeadUpdate, actor: User) -> LeadSummary:
        lead = await self.repo.get_lead(lead_id)
        if lead is None:
            raise NotFoundException("Lead not found", code="LEAD_NOT_FOUND")
        scope = await self._assert_record_access(
            actor=actor, owner_id=lead.user_id, team_id=lead.team_id
        )
        changes = payload.model_dump(exclude_unset=True)
        if "source" in changes and changes["source"]:
            changes["source"] = changes["source"].strip().lower()
        old_values: dict[str, Any] = {}
        new_values: dict[str, Any] = {}
        new_owner = changes.pop("assigned_user_id", None)
        if new_owner is not None and new_owner != lead.user_id:
            if scope.is_executive:
                raise ForbiddenException(
                    "Only supervisors and administrators can reassign leads",
                    code="REASSIGN_FORBIDDEN",
                )
            assignee = await self._resolve_assignee(scope=scope, user_id=new_owner)
            old_values["assigned_user_id"] = str(lead.user_id)
            new_values["assigned_user_id"] = str(assignee.id)
            # Visibility follows the owner, as for customers.
            lead.user_id = assignee.id
            lead.team_id = assignee.team_id
            await Notices(self.session).lead_assigned(lead, actor)
        for field, value in changes.items():
            current = getattr(lead, field)
            if current != value:
                old_values[field] = None if current is None else str(current)
                new_values[field] = None if value is None else str(value)
                setattr(lead, field, value)
        if new_values:
            lead.last_activity_at = utcnow()
            await self.audit.record(
                action="LEAD_UPDATED",
                entity_type="lead",
                entity_id=str(lead.id),
                actor_user_id=actor.id,
                actor_role=actor.role.value,
                old_values=old_values,
                new_values=new_values,
            )
            await LeadScoringService(self.session).recompute([lead.id])
        await self.session.commit()
        return await self._lead_summary(lead)

    async def update_lead_status(
        self, *, lead_id: UUID, status: LeadStatus, actor: User
    ) -> LeadSummary:
        lead = await self.repo.get_lead(lead_id)
        if lead is None:
            raise NotFoundException("Lead not found", code="LEAD_NOT_FOUND")
        await self._assert_record_access(actor=actor, owner_id=lead.user_id, team_id=lead.team_id)
        old_status = lead.status.value
        if status != lead.status:
            lead.stage_changed_at = utcnow()
        lead.status = status
        lead.last_activity_at = utcnow()
        await LeadScoringService(self.session).recompute([lead.id])
        await self.audit.record(
            action="LEAD_STATUS_UPDATED",
            entity_type="lead",
            entity_id=str(lead.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            old_values={"status": old_status},
            new_values={"status": status.value},
        )
        await self.session.commit()
        return await self._lead_summary(lead)

    async def list_sample_trials(
        self, *, actor: User, page: int = 1, page_size: int = 50
    ) -> tuple[list[SampleTrialSummary], int]:
        items, total = await self.repo.list_sample_trials(
            scope=await self._scope(actor), page=page, page_size=page_size
        )
        return [SampleTrialSummary.model_validate(t) for t in items], total

    async def create_sample_trial(
        self, *, payload: SampleTrialCreate, actor: User
    ) -> SampleTrialSummary:
        if (payload.lead_id is None and payload.customer_id is None) or (
            payload.lead_id is not None and payload.customer_id is not None
        ):
            raise AppException(
                "Provide exactly one of lead_id or customer_id", code="INVALID_TARGET"
            )

        if await self.repo.get_product_by_sku(payload.product_sku) is None:
            raise NotFoundException("Product SKU not found", code="PRODUCT_NOT_FOUND")

        if payload.lead_id is not None:
            lead = await self.repo.get_lead(payload.lead_id)
            if lead is None:
                raise NotFoundException("Lead not found", code="LEAD_NOT_FOUND")
            await self._assert_record_access(
                actor=actor, owner_id=lead.user_id, team_id=lead.team_id
            )

        if payload.customer_id is not None:
            cust = await self.repo.get_customer(payload.customer_id)
            if cust is None:
                raise NotFoundException("Customer not found", code="CUSTOMER_NOT_FOUND")
            await self._assert_record_access(
                actor=actor, owner_id=cust.assigned_user_id, team_id=cust.team_id
            )

        trial = SampleTrial(
            lead_id=payload.lead_id,
            customer_id=payload.customer_id,
            user_id=actor.id,
            team_id=actor.team_id,
            product_sku=payload.product_sku,
            quantity=payload.quantity,
            machine_rpm=payload.machine_rpm,
            thread_tension=payload.thread_tension,
            status=payload.status,
            feedback_notes=payload.feedback_notes,
        )
        self.session.add(trial)
        await self.session.flush()
        await self.audit.record(
            action="SAMPLE_TRIAL_CREATED",
            entity_type="sample_trial",
            entity_id=str(trial.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={
                "lead_id": str(payload.lead_id) if payload.lead_id else None,
                "customer_id": str(payload.customer_id) if payload.customer_id else None,
            },
        )
        if payload.lead_id is not None:
            lead = await self.repo.get_lead(payload.lead_id)
            if lead is not None:
                lead.last_activity_at = utcnow()
                await LeadScoringService(self.session).recompute([lead.id])
        await self.session.commit()
        return SampleTrialSummary.model_validate(trial)
