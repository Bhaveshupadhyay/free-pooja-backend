"""Translate between domain entities and table rows."""

from __future__ import annotations

from free_pooja.db.tables import OrderRecordingRow, OrderRow
from free_pooja.domain.enums import (
    DakshinaChoice,
    Gender,
    Intention,
    OrderChannel,
    OrderMode,
    OrderStatus,
    PlaceForm,
    RecordingSlot,
)
from free_pooja.domain.models import DevoteeDetails, Order, Recording


def order_to_row(order: Order, row: OrderRow | None = None) -> OrderRow:
    row = row or OrderRow(id=order.id)
    d = order.details
    row.short_code = order.short_code
    row.access_token_hash = order.access_token_hash
    row.status = order.status.value
    row.channel = order.channel.value
    row.mode = order.mode.value
    row.name = d.name
    row.name_dev = d.name_dev
    row.parent_name = d.parent_name
    row.parent_name_dev = d.parent_name_dev
    row.gotra = d.gotra
    row.gotra_dev = d.gotra_dev
    row.city = d.city
    row.city_dev = d.city_dev
    row.place_form = d.place_form.value
    row.has_family = d.has_family
    row.family_names = d.family_names
    row.family_names_dev = d.family_names_dev
    row.gender = d.gender.value
    row.intention = d.intention.value
    row.suite = d.suite.value
    row.asset_version = order.asset_version
    row.ip_hash = order.ip_hash
    row.session_id = order.session_id
    row.idempotency_key_hash = order.idempotency_key_hash
    row.dakshina_tap = order.dakshina_tap.value if order.dakshina_tap else None
    row.dakshina_paid_claimed = order.dakshina_paid_claimed
    row.wa_message_at = order.wa_message_at
    row.muhurat_at = order.muhurat_at
    row.sankalp_started_at = order.sankalp_started_at
    row.confirmed_at = order.confirmed_at
    row.last_activity_at = order.last_activity_at
    if order.created_at is not None:
        row.created_at = order.created_at
    return row


def row_to_order(row: OrderRow) -> Order:
    return Order(
        id=row.id,
        short_code=row.short_code,
        access_token_hash=row.access_token_hash,
        status=OrderStatus(row.status),
        channel=OrderChannel(row.channel),
        mode=OrderMode(row.mode),
        details=DevoteeDetails(
            name=row.name,
            name_dev=row.name_dev,
            parent_name=row.parent_name,
            parent_name_dev=row.parent_name_dev,
            gotra=row.gotra,
            gotra_dev=row.gotra_dev,
            city=row.city,
            city_dev=row.city_dev,
            place_form=PlaceForm(row.place_form),
            has_family=row.has_family,
            family_names=row.family_names,
            family_names_dev=row.family_names_dev,
            gender=Gender(row.gender),
            intention=Intention(row.intention),
        ),
        asset_version=row.asset_version,
        ip_hash=row.ip_hash,
        session_id=row.session_id,
        idempotency_key_hash=row.idempotency_key_hash,
        dakshina_tap=DakshinaChoice(row.dakshina_tap) if row.dakshina_tap else None,
        dakshina_paid_claimed=row.dakshina_paid_claimed,
        wa_message_at=row.wa_message_at,
        muhurat_at=row.muhurat_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        sankalp_started_at=row.sankalp_started_at,
        confirmed_at=row.confirmed_at,
        last_activity_at=row.last_activity_at,
    )


def row_to_recording(row: OrderRecordingRow) -> Recording:
    return Recording(
        order_id=row.order_id,
        slot=RecordingSlot(row.slot),
        storage_key=row.storage_key,
        mime=row.mime,
        size_bytes=row.size_bytes,
        duration_s=row.duration_s,
        speech_s=row.speech_s,
        uploaded_at=row.uploaded_at,
    )
