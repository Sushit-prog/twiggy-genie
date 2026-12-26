"""Cart/order confirmation SECURITY DEFINER write API.

Downgrade limitation (0003 -> 0002): restoring the old composite FK
order_confirmations(cart_id, restaurant_id) -> carts(id, restaurant_id) is safe
only when every existing confirmation still matches a cart row with the same
restaurant_id. Post-redemption cart clears may leave carts.restaurant_id NULL
while confirmations remain, making that old FK incompatible. Downgrade locks
carts, cart_items and order_confirmations with SHARE ROW EXCLUSIVE before a
read-only compatibility preflight, holds those locks until the migration
transaction commits, and aborts before any destructive DDL when incompatible
rows exist.
"""

import re
from collections.abc import Sequence

from alembic import op

_DOLLAR_TAG = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def _split_statements(sql: str) -> list[str]:
    statements: list[str] = []
    start = 0
    i = 0
    length = len(sql)
    while i < length:
        tag = _DOLLAR_TAG.match(sql, i)
        if tag is not None:
            end = sql.find(tag.group(0), tag.end())
            if end < 0:
                raise ValueError("unterminated dollar-quoted string in migration SQL")
            i = end + len(tag.group(0))
            continue
        if sql[i] == "'":
            i += 1
            while i < length:
                if sql[i] == "'":
                    if i + 1 < length and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if sql[i] == ";":
            statement = sql[start:i].strip()
            if statement:
                statements.append(statement)
            i += 1
            start = i
            continue
        i += 1
    statement = sql[start:].strip()
    if statement:
        statements.append(statement)
    return statements


def _execute(sql: str) -> None:
    for statement in _split_statements(sql):
        op.execute(statement)


revision: str = "0003_cart_order_write_api"
down_revision: str | None = "0002_confirmation_cart_integrity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTION_SIGNATURES = (
    "public.create_cart(uuid)",
    "public.add_cart_item(uuid, uuid, varchar, integer)",
    "public.update_cart_item_quantity(uuid, uuid, uuid, integer)",
    "public.remove_cart_item(uuid, uuid, uuid)",
    "public.clear_cart(uuid, uuid)",
    "public.cart_preview(uuid, uuid)",
    "public.issue_confirmation(uuid, uuid, uuid, varchar, varchar, timestamptz)",
    "public.redeem_confirmation(uuid, varchar, varchar, uuid)",
    "public.cancel_order(uuid, uuid, timestamptz)",
    "public.get_order(uuid, uuid)",
)

_PREFLIGHT = """
DO $$
DECLARE
    v_count integer;
BEGIN
    IF current_setting('server_version_num')::integer / 10000 <> 16 THEN
        RAISE EXCEPTION 'P2 0003 requires PostgreSQL 16; server is %',
            current_setting('server_version');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_owner')
        OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_app') THEN
        RAISE EXCEPTION 'P2 0003 blocker: required roles are missing';
    END IF;
    IF NOT (
        (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user)
        OR pg_catalog.pg_has_role(current_user, 'twiggy_owner', 'USAGE')
    ) THEN
        RAISE EXCEPTION
            'P2 0003 blocker: migration role % cannot SET ROLE twiggy_owner',
            current_user;
    END IF;
    IF pg_catalog.pg_has_role('twiggy_app', 'twiggy_owner', 'MEMBER') THEN
        RAISE EXCEPTION 'P2 0003 blocker: twiggy_app must not be a member of twiggy_owner';
    END IF;
    SELECT count(*) INTO v_count
      FROM pg_catalog.pg_proc
     WHERE pronamespace = 'public'::regnamespace
       AND proname IN (
           'cart_fingerprint', 'assert_order_total', 'tg_orders_require_redeemed_confirmation'
       );
    IF v_count <> 3 THEN
        RAISE EXCEPTION 'P2 0003 blocker: M1 functions from 0002 are missing';
    END IF;
END $$;
SET LOCAL ROLE twiggy_owner;
"""

_CONSTRAINT_FIX = """
ALTER TABLE public.order_confirmations
    DROP CONSTRAINT fk_order_confirmations_cart_restaurant;
ALTER TABLE public.order_confirmations
    ADD CONSTRAINT fk_order_confirmations_restaurant_id
    FOREIGN KEY (restaurant_id) REFERENCES public.restaurants(id) ON DELETE RESTRICT;

CREATE OR REPLACE FUNCTION public.tg_order_confirmations_cart_restaurant_check()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_cart_restaurant varchar(16);
BEGIN
    SELECT c.restaurant_id INTO v_cart_restaurant
      FROM public.carts c WHERE c.id = NEW.cart_id;
    IF NOT FOUND OR v_cart_restaurant IS DISTINCT FROM NEW.restaurant_id THEN
        RAISE EXCEPTION
            'insert or update on table "order_confirmations" violates foreign key constraint '
            '"fk_order_confirmations_cart_restaurant"'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END
$fn$;

CREATE TRIGGER trg_order_confirmations_cart_restaurant_check
    BEFORE INSERT OR UPDATE ON public.order_confirmations
    FOR EACH ROW EXECUTE FUNCTION public.tg_order_confirmations_cart_restaurant_check();

REVOKE ALL ON FUNCTION public.tg_order_confirmations_cart_restaurant_check() FROM PUBLIC;
"""

_FUNCTIONS = """
CREATE OR REPLACE FUNCTION public.create_cart(p_user_id uuid)
RETURNS uuid
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_cart_id uuid;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = p_user_id) THEN
        RAISE EXCEPTION 'P2: user does not exist' USING ERRCODE = 'P0002';
    END IF;
    SELECT c.id INTO v_cart_id FROM public.carts c WHERE c.user_id = p_user_id;
    IF FOUND THEN
        RETURN v_cart_id;
    END IF;
    INSERT INTO public.carts (id, user_id) VALUES (gen_random_uuid(), p_user_id)
        RETURNING id INTO v_cart_id;
    RETURN v_cart_id;
END
$fn$;

CREATE OR REPLACE FUNCTION public.add_cart_item(
    p_user_id uuid,
    p_cart_id uuid,
    p_dish_id varchar(16),
    p_quantity integer
)
RETURNS uuid
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_dish record;
    v_item_id uuid;
BEGIN
    IF p_quantity IS NULL OR p_quantity <= 0 THEN
        RAISE EXCEPTION 'P2: quantity must be positive' USING ERRCODE = 'P0002';
    END IF;
    PERFORM 1 FROM public.carts c
     WHERE c.id = p_cart_id AND c.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: cart not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    SELECT d.id, d.name, d.price::numeric(10, 2) AS price,
           d.restaurant_id, r.is_open
      INTO v_dish
      FROM public.dishes d
      JOIN public.restaurants r ON r.id = d.restaurant_id
     WHERE d.id = p_dish_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: dish % is unavailable', p_dish_id USING ERRCODE = 'P0002';
    END IF;
    IF NOT v_dish.is_open THEN
        RAISE EXCEPTION 'P2: restaurant % is closed', v_dish.restaurant_id
            USING ERRCODE = 'P0002';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.carts c
         WHERE c.id = p_cart_id
           AND c.restaurant_id IS NOT NULL
           AND c.restaurant_id <> v_dish.restaurant_id
    ) THEN
        RAISE EXCEPTION 'P2: cart belongs to a different restaurant' USING ERRCODE = 'P0002';
    END IF;
    INSERT INTO public.cart_items (
        id, cart_id, dish_id, restaurant_id, name_at_add, quantity, unit_price
    ) VALUES (
        gen_random_uuid(), p_cart_id, v_dish.id, v_dish.restaurant_id,
        v_dish.name, p_quantity, v_dish.price
    )
    RETURNING id INTO v_item_id;
    RETURN v_item_id;
END
$fn$;

CREATE OR REPLACE FUNCTION public.update_cart_item_quantity(
    p_user_id uuid,
    p_cart_id uuid,
    p_cart_item_id uuid,
    p_quantity integer
)
RETURNS void
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_item record;
BEGIN
    IF p_quantity IS NULL OR p_quantity <= 0 THEN
        RAISE EXCEPTION 'P2: quantity must be positive' USING ERRCODE = 'P0002';
    END IF;
    PERFORM 1 FROM public.carts c
     WHERE c.id = p_cart_id AND c.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: cart not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    PERFORM 1 FROM public.cart_items ci
     WHERE ci.id = p_cart_item_id AND ci.cart_id = p_cart_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: cart item not found' USING ERRCODE = 'P0002';
    END IF;
    SELECT ci.dish_id, ci.name_at_add, d.name AS catalog_name,
           d.price::numeric(10, 2) AS price, r.is_open
      INTO v_item
      FROM public.cart_items ci
      JOIN public.dishes d
        ON d.id = ci.dish_id AND d.restaurant_id = ci.restaurant_id
      JOIN public.restaurants r ON r.id = d.restaurant_id
     WHERE ci.id = p_cart_item_id AND ci.cart_id = p_cart_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: dish % is unavailable', v_item.dish_id USING ERRCODE = 'P0002';
    END IF;
    IF v_item.name_at_add IS DISTINCT FROM v_item.catalog_name THEN
        RAISE EXCEPTION 'P2: catalog approval changed for dish %; remove and re-add',
            v_item.dish_id USING ERRCODE = 'P0002';
    END IF;
    IF NOT v_item.is_open THEN
        RAISE EXCEPTION 'P2: restaurant is closed' USING ERRCODE = 'P0002';
    END IF;
    UPDATE public.cart_items ci
       SET quantity = p_quantity,
           unit_price = v_item.price
     WHERE ci.id = p_cart_item_id AND ci.cart_id = p_cart_id;
END
$fn$;

CREATE OR REPLACE FUNCTION public.remove_cart_item(
    p_user_id uuid,
    p_cart_id uuid,
    p_cart_item_id uuid
)
RETURNS void
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_deleted integer;
BEGIN
    PERFORM 1 FROM public.carts c
     WHERE c.id = p_cart_id AND c.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: cart not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    DELETE FROM public.cart_items ci
     WHERE ci.id = p_cart_item_id AND ci.cart_id = p_cart_id;
    GET DIAGNOSTICS v_deleted = ROW_COUNT;
    IF v_deleted <> 1 THEN
        RAISE EXCEPTION 'P2: cart item not found' USING ERRCODE = 'P0002';
    END IF;
END
$fn$;

CREATE OR REPLACE FUNCTION public.clear_cart(p_user_id uuid, p_cart_id uuid)
RETURNS void
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    PERFORM 1 FROM public.carts c
     WHERE c.id = p_cart_id AND c.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: cart not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    DELETE FROM public.cart_items ci WHERE ci.cart_id = p_cart_id;
END
$fn$;

CREATE OR REPLACE FUNCTION public.cart_preview(p_user_id uuid, p_cart_id uuid)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_cart record;
    v_items jsonb := '[]'::jsonb;
    v_total numeric(14, 2) := 0;
    v_fingerprint text;
    r record;
BEGIN
    SELECT c.restaurant_id, c.version INTO v_cart
      FROM public.carts c WHERE c.id = p_cart_id AND c.user_id = p_user_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: cart not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    IF v_cart.restaurant_id IS NULL THEN
        RAISE EXCEPTION 'P2: cart is empty' USING ERRCODE = 'P0002';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.restaurants r2
         WHERE r2.id = v_cart.restaurant_id AND r2.is_open
    ) THEN
        RAISE EXCEPTION 'P2: restaurant % is closed', v_cart.restaurant_id
            USING ERRCODE = 'P0002';
    END IF;

    FOR r IN
        SELECT ci.dish_id, ci.name_at_add, ci.quantity,
               ci.unit_price AS stored_price,
               d.name AS catalog_name, d.price::numeric(10, 2) AS price
          FROM public.cart_items ci
          JOIN public.dishes d
            ON d.id = ci.dish_id AND d.restaurant_id = ci.restaurant_id
         WHERE ci.cart_id = p_cart_id
         ORDER BY ci.dish_id COLLATE "C"
    LOOP
        IF r.name_at_add IS DISTINCT FROM r.catalog_name THEN
            RAISE EXCEPTION 'P2: catalog approval changed for dish %; remove and re-add',
                r.dish_id USING ERRCODE = 'P0002';
        END IF;
        IF r.stored_price IS DISTINCT FROM r.price THEN
            RAISE EXCEPTION 'P2: catalog price changed for dish %; refresh cart item',
                r.dish_id USING ERRCODE = 'P0002';
        END IF;
        v_total := v_total + (r.quantity * r.price)::numeric(12, 2);
        v_items := v_items || jsonb_build_array(jsonb_build_object(
            'dish_id', r.dish_id,
            'name', r.catalog_name,
            'quantity', r.quantity,
            'unit_price', r.price,
            'line_total', (r.quantity * r.price)::numeric(12, 2)
        ));
    END LOOP;
    IF jsonb_array_length(v_items) = 0 THEN
        RAISE EXCEPTION 'P2: cart is empty' USING ERRCODE = 'P0002';
    END IF;
    v_fingerprint := public.cart_fingerprint(p_cart_id);
    RETURN jsonb_build_object(
        'cart_id', p_cart_id,
        'user_id', p_user_id,
        'restaurant_id', v_cart.restaurant_id,
        'cart_version', v_cart.version,
        'currency', 'INR',
        'total_amount', v_total,
        'cart_fingerprint', v_fingerprint,
        'items', v_items
    );
END
$fn$;

CREATE OR REPLACE FUNCTION public.issue_confirmation(
    p_confirmation_id uuid,
    p_user_id uuid,
    p_cart_id uuid,
    p_token_hash varchar(64),
    p_key_id varchar(64),
    p_expires_at timestamptz
)
RETURNS uuid
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_now timestamptz := clock_timestamp();
    v_preview jsonb;
    v_version integer;
BEGIN
    IF p_token_hash IS NULL OR p_token_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'P2: confirmation token hash is invalid' USING ERRCODE = 'P0002';
    END IF;
    IF p_key_id IS NULL OR p_key_id !~ '^[A-Za-z0-9_-]{1,64}$' THEN
        RAISE EXCEPTION 'P2: confirmation key id is invalid' USING ERRCODE = 'P0002';
    END IF;
    IF p_expires_at IS NULL OR p_expires_at <= v_now
        OR p_expires_at > v_now + interval '15 minutes' THEN
        RAISE EXCEPTION 'P2: confirmation expiry is out of range' USING ERRCODE = 'P0002';
    END IF;

    PERFORM 1 FROM public.carts c
     WHERE c.id = p_cart_id AND c.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: cart not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    v_preview := public.cart_preview(p_user_id, p_cart_id);
    v_version := (v_preview->>'cart_version')::integer;

    UPDATE public.order_confirmations oc
       SET revoked_at = v_now
     WHERE oc.cart_id = p_cart_id
       AND oc.cart_version <> v_version
       AND oc.used_at IS NULL
       AND oc.revoked_at IS NULL;

    INSERT INTO public.order_confirmations (
        id, user_id, cart_id, restaurant_id, cart_version, cart_fingerprint,
        total_amount, currency, key_id, token_hash, expires_at, created_at
    ) VALUES (
        p_confirmation_id,
        p_user_id,
        p_cart_id,
        v_preview->>'restaurant_id',
        v_version,
        v_preview->>'cart_fingerprint',
        (v_preview->>'total_amount')::numeric(10, 2),
        'INR',
        p_key_id,
        p_token_hash,
        p_expires_at,
        v_now
    );
    RETURN p_confirmation_id;
END
$fn$;

CREATE OR REPLACE FUNCTION public.redeem_confirmation(
    p_confirmation_id uuid,
    p_key_id varchar(64),
    p_token_hash varchar(64),
    p_user_id uuid
)
RETURNS uuid
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_cart_id uuid;
    c public.order_confirmations%ROWTYPE;
    v_fingerprint text;
    v_preview jsonb;
    v_now timestamptz;
    v_updated integer;
    v_order_id uuid := gen_random_uuid();
BEGIN
    SELECT oc.cart_id INTO v_cart_id
      FROM public.order_confirmations oc WHERE oc.id = p_confirmation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END IF;

    PERFORM 1 FROM public.carts c2
     WHERE c2.id = v_cart_id AND c2.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END IF;

    SELECT * INTO c
      FROM public.order_confirmations oc WHERE oc.id = p_confirmation_id
       FOR UPDATE;
    v_now := clock_timestamp();
    IF NOT FOUND
        OR c.user_id <> p_user_id
        OR c.key_id IS DISTINCT FROM p_key_id
        OR c.token_hash IS DISTINCT FROM p_token_hash
        OR c.used_at IS NOT NULL
        OR c.revoked_at IS NOT NULL
        OR c.expires_at <= v_now THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END IF;

    BEGIN
        v_fingerprint := public.cart_fingerprint(v_cart_id);
    EXCEPTION WHEN check_violation THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END;
    IF v_fingerprint IS DISTINCT FROM c.cart_fingerprint THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END IF;
    BEGIN
        v_preview := public.cart_preview(p_user_id, v_cart_id);
    EXCEPTION WHEN check_violation THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END;
    IF (v_preview->>'cart_version')::integer <> c.cart_version
        OR (v_preview->>'cart_fingerprint') <> c.cart_fingerprint
        OR (v_preview->>'restaurant_id') <> c.restaurant_id
        OR (v_preview->>'total_amount')::numeric(10, 2) <> c.total_amount THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END IF;

    UPDATE public.order_confirmations oc
       SET used_at = v_now
     WHERE oc.id = p_confirmation_id
       AND oc.used_at IS NULL
       AND oc.revoked_at IS NULL;
    GET DIAGNOSTICS v_updated = ROW_COUNT;
    IF v_updated <> 1 THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END IF;

    UPDATE public.order_confirmations oc
       SET revoked_at = v_now
     WHERE oc.cart_id = v_cart_id
       AND oc.id <> p_confirmation_id
       AND oc.used_at IS NULL
       AND oc.revoked_at IS NULL;

    INSERT INTO public.orders (
        id, user_id, restaurant_id, confirmation_id, total_amount, currency,
        confirmed_at, status
    ) VALUES (
        v_order_id, p_user_id, c.restaurant_id, p_confirmation_id,
        c.total_amount, 'INR', v_now, 'confirmed'
    );

    INSERT INTO public.order_items (
        id, order_id, dish_id_snapshot, name_snapshot, quantity, unit_price, line_total
    )
    SELECT
        gen_random_uuid(),
        v_order_id,
        ci.dish_id,
        d.name,
        ci.quantity,
        d.price::numeric(10, 2),
        (ci.quantity * d.price::numeric(10, 2))::numeric(12, 2)
      FROM public.cart_items ci
      JOIN public.dishes d
        ON d.id = ci.dish_id AND d.restaurant_id = ci.restaurant_id
     WHERE ci.cart_id = v_cart_id;

    DELETE FROM public.cart_items ci WHERE ci.cart_id = v_cart_id;
    RETURN v_order_id;
END
$fn$;

CREATE OR REPLACE FUNCTION public.cancel_order(
    p_user_id uuid,
    p_order_id uuid,
    p_cancelled_at timestamptz DEFAULT NULL
)
RETURNS void
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_order public.orders%ROWTYPE;
    v_cancelled_at timestamptz;
BEGIN
    SELECT * INTO v_order
      FROM public.orders o WHERE o.id = p_order_id AND o.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: order not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    IF v_order.status <> 'confirmed' THEN
        RAISE EXCEPTION 'P2: order cannot be cancelled' USING ERRCODE = 'P0002';
    END IF;
    v_cancelled_at := coalesce(p_cancelled_at, clock_timestamp());
    IF v_cancelled_at < v_order.confirmed_at THEN
        RAISE EXCEPTION 'P2: cancellation timestamp precedes confirmation'
            USING ERRCODE = 'P0002';
    END IF;
    UPDATE public.orders o
       SET status = 'cancelled',
           cancelled_at = v_cancelled_at
     WHERE o.id = p_order_id;
END
$fn$;

CREATE OR REPLACE FUNCTION public.get_order(p_user_id uuid, p_order_id uuid)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_order public.orders%ROWTYPE;
    v_items jsonb;
BEGIN
    SELECT * INTO v_order
      FROM public.orders o WHERE o.id = p_order_id AND o.user_id = p_user_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: order not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    SELECT coalesce(
        jsonb_agg(
            jsonb_build_object(
                'dish_id_snapshot', oi.dish_id_snapshot,
                'name_snapshot', oi.name_snapshot,
                'quantity', oi.quantity,
                'unit_price', oi.unit_price,
                'line_total', oi.line_total
            ) ORDER BY oi.dish_id_snapshot COLLATE "C"
        ),
        '[]'::jsonb
    ) INTO v_items
      FROM public.order_items oi WHERE oi.order_id = p_order_id;
    RETURN jsonb_build_object(
        'id', v_order.id,
        'user_id', v_order.user_id,
        'restaurant_id', v_order.restaurant_id,
        'confirmation_id', v_order.confirmation_id,
        'status', v_order.status,
        'total_amount', v_order.total_amount,
        'currency', v_order.currency,
        'created_at', v_order.created_at,
        'confirmed_at', v_order.confirmed_at,
        'cancelled_at', v_order.cancelled_at,
        'items', v_items
    );
END
$fn$;
"""

_PRIVILEGES = """
REVOKE ALL ON FUNCTION public.create_cart(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.add_cart_item(uuid, uuid, varchar, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.update_cart_item_quantity(uuid, uuid, uuid, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.remove_cart_item(uuid, uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.clear_cart(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.cart_preview(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.issue_confirmation(uuid, uuid, uuid, varchar, varchar, timestamptz)
    FROM PUBLIC;
REVOKE ALL ON FUNCTION public.redeem_confirmation(uuid, varchar, varchar, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.cancel_order(uuid, uuid, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.get_order(uuid, uuid) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION public.create_cart(uuid) TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.add_cart_item(uuid, uuid, varchar, integer) TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.update_cart_item_quantity(uuid, uuid, uuid, integer)
    TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.remove_cart_item(uuid, uuid, uuid) TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.clear_cart(uuid, uuid) TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.cart_preview(uuid, uuid) TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.issue_confirmation(
    uuid, uuid, uuid, varchar, varchar, timestamptz
) TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.redeem_confirmation(uuid, varchar, varchar, uuid) TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.cancel_order(uuid, uuid, timestamptz) TO twiggy_app;
GRANT EXECUTE ON FUNCTION public.get_order(uuid, uuid) TO twiggy_app;
RESET ROLE;
"""


def upgrade() -> None:
    _execute(_PREFLIGHT)
    _execute(_CONSTRAINT_FIX)
    _execute(_FUNCTIONS)
    _execute(_PRIVILEGES)


_DOWNGRADE_PREFLIGHT = """
SET LOCAL ROLE twiggy_owner;
LOCK TABLE public.carts, public.cart_items, public.order_confirmations
    IN SHARE ROW EXCLUSIVE MODE;
DO $$
DECLARE
    v_incompatible bigint;
    v_orphan bigint;
BEGIN
    IF current_setting('server_version_num')::integer / 10000 <> 16 THEN
        RAISE EXCEPTION 'P2 0003 downgrade requires PostgreSQL 16; server is %',
            current_setting('server_version');
    END IF;

    SELECT count(*) INTO v_orphan
      FROM public.order_confirmations oc
      LEFT JOIN public.carts c ON c.id = oc.cart_id
     WHERE c.id IS NULL OR c.user_id <> oc.user_id;
    IF v_orphan <> 0 THEN
        RAISE EXCEPTION
            'P2 0003 downgrade blocker: % confirmation(s) have no matching owned cart',
            v_orphan USING ERRCODE = '23503';
    END IF;

    SELECT count(*) INTO v_incompatible
      FROM public.order_confirmations oc
      JOIN public.carts c ON c.id = oc.cart_id
     WHERE c.restaurant_id IS DISTINCT FROM oc.restaurant_id;
    IF v_incompatible <> 0 THEN
        RAISE EXCEPTION
            'P2 0003 downgrade blocker: % confirmation(s) are incompatible with '
            'carts.restaurant_id; cannot restore '
            'fk_order_confirmations_cart_restaurant',
            v_incompatible USING ERRCODE = '23514';
    END IF;
END $$;
"""


def downgrade() -> None:
    revokes = "\n".join(
        f"REVOKE EXECUTE ON FUNCTION {signature} FROM twiggy_app;"
        for signature in _FUNCTION_SIGNATURES
    )
    drops = "\n".join(
        f"DROP FUNCTION IF EXISTS {signature};" for signature in reversed(_FUNCTION_SIGNATURES)
    )
    _execute(_DOWNGRADE_PREFLIGHT)
    _execute(
        "DROP TRIGGER IF EXISTS trg_order_confirmations_cart_restaurant_check "
        "ON public.order_confirmations;\n"
        "DROP FUNCTION IF EXISTS public.tg_order_confirmations_cart_restaurant_check();\n"
        "ALTER TABLE public.order_confirmations "
        "ADD CONSTRAINT fk_order_confirmations_cart_restaurant "
        "FOREIGN KEY (cart_id, restaurant_id) "
        "REFERENCES public.carts (id, restaurant_id) ON DELETE RESTRICT;\n"
        "ALTER TABLE public.order_confirmations "
        "DROP CONSTRAINT fk_order_confirmations_restaurant_id;\n"
        f"{revokes}\n{drops}\n"
        "RESET ROLE;"
    )
