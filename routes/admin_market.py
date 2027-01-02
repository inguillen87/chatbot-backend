from functools import wraps

from flask import Blueprint, request, jsonify, g, abort
from models import db, MarketOrder, MarketOrderItem, CatalogoItem, TenantProfile
from utils.auth_helpers import token_requerido
from utils.tenant import require_tenant
from utils.auth_decorators import _is_authorized_for_tenant
from utils.permissions import require_role
from services.notification_settings_contract import (
    NotificationSettingsError,
    merge_notification_update,
    notification_hooks_snapshot,
    parse_notification_update,
)

admin_market_bp = Blueprint('admin_market', __name__)


def own_tenant_only(view):
    """The organization comes from the address, so being signed in is not enough: it has to be theirs."""

    @wraps(view)
    def guarded(user, *args, **kwargs):
        tenant = g.tenant_profile
        if not _is_authorized_for_tenant(user, tenant_id=tenant.id, tenant_slug=tenant.slug):
            return jsonify({"error": "No tenés acceso a esta organización.", "reason_code": "tenant_forbidden"}), 403
        return view(user, *args, **kwargs)

    return guarded

@admin_market_bp.route('/orders', methods=['GET'])
@token_requerido
@require_role("admin", "empleado", "super_admin")
@require_tenant
@own_tenant_only
def list_orders(user, slug):
    """List orders for the current tenant."""
    # Enforce authorization using the new decorator logic
    if not _is_authorized_for_tenant(user, tenant_slug=slug):
        # Even if require_tenant populates g.tenant_profile, this check ensures the user belongs to it.
        # If the user has a tenant_id, it is the source of truth.
        if user.tenant_id and g.tenant_profile.id != user.tenant_id:
             abort(403, description=f"Acceso denegado al tenant '{slug}'. Tu token está asociado con otro tenant.")

    # Filter by status, channel
    status = request.args.get('status')
    channel = request.args.get('channel')

    # DERIVE tenant_id FROM THE AUTHENTICATED USER, NOT THE URL SLUG
    # This is the key fix: ignore slug and use the user's assigned tenant.
    tenant_id = user.tenant_id
    if not tenant_id:
        # Fallback for older users or different auth flows, but still prioritize token context over URL
        tenant_id = g.tenant_profile.id

    query = MarketOrder.legacy_safe_query().filter_by(tenant_id=tenant_id)


    if status:
        query = query.filter_by(status=status)
    if channel:
        query = query.filter_by(channel=channel)

    orders = query.order_by(MarketOrder.created_at.desc()).limit(50).all()

    return jsonify({
        "orders": [{
            "id": o.id,
            "status": o.status,
            "channel": o.channel,
            "total": float(o.total_monetary or 0),
            "contact": o.contact_name,
            "external_id": o.external_order_id,
            "items_count": len(o.items),
            "created_at": o.created_at.isoformat() if o.created_at else None
        } for o in orders]
    })

@admin_market_bp.route('/orders', methods=['POST'])
@token_requerido
@require_role("admin", "empleado", "super_admin")
@require_tenant
@own_tenant_only
def create_order(user, slug):
    """Create a manual order."""
    data = request.get_json()

    tenant_id = g.tenant_profile.id

    # Client info
    contact_name = data.get('contact_name') or "Cliente Mostrador"
    contact_phone = data.get('contact_phone')
    contact_email = data.get('contact_email')

    order = MarketOrder(
        tenant_id=tenant_id,
        user_id=user.id if not data.get('anonymous') else None,
        status='confirmed', # Manual orders usually start confirmed
        channel='manual',
        contact_name=contact_name,
        contact_phone=contact_phone,
        contact_email=contact_email,
        note=data.get('note')
    )

    # Process Items
    items_data = data.get('items', [])
    total = 0

    for item_d in items_data:
        product_id = item_d.get('product_id')
        qty = int(item_d.get('quantity', 1))
        price = float(item_d.get('price', 0))

        # If product_id provided, fetch details for snapshot if price missing
        if product_id and price == 0:
            prod = db.session.get(CatalogoItem, product_id)
            if prod:
                # Try to parse price from string if necessary, or use numeric
                try:
                    price = float(prod.precio_monetario or 0)
                except:
                    price = 0

        total += price * qty

        order_item = MarketOrderItem(
            order=order,
            product_id=product_id,
            quantity=qty,
            price_monetary=price,
            name_snapshot=item_d.get('name', 'Producto Manual')
        )
        # Assuming MarketOrder relationship manages the add, but safe to add explicit
        # db.session.add(order_item) # relationship back_populates handles this if order added

    order.total_monetary = total
    db.session.add(order)
    db.session.commit()

    return jsonify({"status": "ok", "order_id": order.id}), 201

@admin_market_bp.route('/orders/<int:order_id>', methods=['PUT'])
@token_requerido
@require_role("admin", "empleado", "super_admin")
@require_tenant
@own_tenant_only
def update_order(user, order_id, slug):
    """Update order status or notes."""
    order = MarketOrder.legacy_safe_query().filter_by(id=order_id, tenant_id=g.tenant_profile.id).first_or_404()
    data = request.get_json()

    if 'status' in data:
        order.status = data['status']
        # Dispatch notification if configured
        from services.notification_dispatcher import dispatch_order_update
        dispatch_order_update(order, f"Estado actualizado a {order.status}")

    if 'note' in data:
        order.note = data['note']

    db.session.commit()
    return jsonify({"status": "ok"})

@admin_market_bp.route('/notifications', methods=['GET', 'PUT'])
@token_requerido
@require_role("admin", "empleado", "super_admin")
@require_tenant
@own_tenant_only
def notification_settings(user, slug):
    """Manage tenant notification settings."""
    tenant = g.tenant_profile

    if not _is_authorized_for_tenant(user, tenant_slug=slug):
        abort(403, description="Acceso denegado.")

    if request.method == 'GET':
        try:
            hooks = notification_hooks_snapshot(tenant.configuracion)
        except NotificationSettingsError as exc:
            return jsonify({"error": str(exc), "reason_code": "notification_settings_stored_invalid"}), 409
        return jsonify({
            "owner_phone": hooks["delivery"]["owner_phone"],
            "telegram_chat_id": hooks["delivery"]["telegram_chat_id"],
            "notification_settings": hooks["preferences"],
        })

    if request.method == 'PUT':
        try:
            update = parse_notification_update(request.get_json(silent=True), legacy=True)
        except NotificationSettingsError as exc:
            return jsonify({"error": str(exc), "reason_code": "notification_settings_invalid"}), 400
        try:
            config, _hooks = merge_notification_update(tenant.configuracion, update)
        except NotificationSettingsError as exc:
            return jsonify({"error": str(exc), "reason_code": "notification_settings_stored_invalid"}), 409
        response = jsonify({"status": "ok"})
        if update:
            tenant.configuracion = config
            db.session.commit()
        return response
