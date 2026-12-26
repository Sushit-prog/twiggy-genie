import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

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


revision: str = "0002_confirmation_cart_integrity"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PREFLIGHT = """
DO $$
DECLARE
    v_role text;
    v_count bigint;
    v_table text;
    v_app record;
BEGIN
    IF current_setting('server_version_num')::integer / 10000 <> 16 THEN
        RAISE EXCEPTION 'P1A.1 0002 requires PostgreSQL 16; server is %',
            current_setting('server_version');
    END IF;

    FOREACH v_role IN ARRAY ARRAY['twiggy_owner', 'twiggy_app', 'twiggy_maintenance'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN', v_role);
        END IF;
    END LOOP;

    IF NOT (
        (SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user)
        OR pg_catalog.pg_has_role(current_user, 'twiggy_owner', 'USAGE')
    ) THEN
        RAISE EXCEPTION
            'P1A.1 0002 blocker: migration role % cannot SET ROLE twiggy_owner '
            'or transfer ownership',
            current_user;
    END IF;

    SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls
      INTO v_app
      FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_app';
    IF NOT v_app.rolcanlogin OR v_app.rolsuper OR v_app.rolcreaterole
        OR v_app.rolcreatedb OR v_app.rolbypassrls THEN
        RAISE EXCEPTION
            'P1A.1 0002 blocker: twiggy_app must be a dedicated LOGIN role '
            'without elevated attributes';
    END IF;
    IF pg_catalog.pg_has_role('twiggy_app', 'twiggy_owner', 'MEMBER') THEN
        RAISE EXCEPTION
            'P1A.1 0002 blocker: twiggy_app must not be a member of twiggy_owner';
    END IF;

    FOREACH v_table IN ARRAY ARRAY[
        'orders', 'order_items', 'order_confirmations', 'cart_items'
    ] LOOP
        EXECUTE format('SELECT count(*) FROM public.%I', v_table) INTO v_count;
        IF v_count <> 0 THEN
            RAISE EXCEPTION
                'P1A.1 0002 precondition failed: public.% has % rows; '
                'migrate only an empty transactional database',
                v_table, v_count;
        END IF;
    END LOOP;
END $$;
"""

_ROLE_SETUP = """
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO twiggy_owner;
GRANT USAGE ON SCHEMA public TO twiggy_app, twiggy_maintenance;
DO $$
DECLARE
    v_table text;
    v_index text;
BEGIN
    FOR v_table IN
        SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public'
    LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO twiggy_owner', v_table);
    END LOOP;
    FOR v_index IN
        SELECT indexname FROM pg_catalog.pg_indexes WHERE schemaname = 'public'
    LOOP
        EXECUTE format('ALTER INDEX public.%I OWNER TO twiggy_owner', v_index);
    END LOOP;
END $$;
SET LOCAL ROLE twiggy_owner;
"""

_FUNCTIONS = """
CREATE OR REPLACE FUNCTION public.cart_fingerprint(p_cart_id uuid)
RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_restaurant_id varchar(16);
    v_version integer;
    v_count integer;
    v_items text := '';
    r record;
BEGIN
    SELECT c.restaurant_id, c.version
      INTO v_restaurant_id, v_version
      FROM public.carts c
     WHERE c.id = p_cart_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'cart % does not exist', p_cart_id;
    END IF;

    SELECT count(*)
      INTO v_count
      FROM public.cart_items ci
     WHERE ci.cart_id = p_cart_id;

    FOR r IN
        SELECT ci.dish_id,
               ci.quantity,
               ci.name_at_add,
               d.name AS catalog_name,
               to_char(d.price::numeric(10, 2), 'FM9999999990.00') AS price_text
          FROM public.cart_items ci
          JOIN public.dishes d
            ON d.id = ci.dish_id
           AND d.restaurant_id = ci.restaurant_id
         WHERE ci.cart_id = p_cart_id
         ORDER BY ci.dish_id COLLATE "C"
    LOOP
        IF r.name_at_add IS DISTINCT FROM r.catalog_name THEN
            RAISE EXCEPTION 'catalog approval changed for dish %', r.dish_id
                USING ERRCODE = '23514';
        END IF;
        v_items := v_items
            || length(r.dish_id)::text || ':' || r.dish_id || ','
            || length(r.catalog_name)::text || ':' || r.catalog_name || ','
            || length(r.quantity::text)::text || ':' || r.quantity::text || ','
            || length(r.price_text)::text || ':' || r.price_text || ',';
    END LOOP;

    RETURN encode(
        sha256(
            convert_to(
                'tg-cart-v1'
                || length('INR')::text || ':' || 'INR' || ','
                || length(p_cart_id::text)::text || ':' || p_cart_id::text || ','
                || length(coalesce(v_restaurant_id, ''))::text || ':'
                    || coalesce(v_restaurant_id, '') || ','
                || length(v_version::text)::text || ':' || v_version::text || ','
                || length(v_count::text)::text || ':' || v_count::text || ','
                || v_items,
                'UTF8'
            )
        ),
        'hex'
    );
END
$fn$;

CREATE OR REPLACE FUNCTION public.assert_order_total(p_order_id uuid)
RETURNS void
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_expected numeric(10, 2);
    v_actual numeric(14, 2);
    v_count integer;
BEGIN
    SELECT o.total_amount INTO v_expected
      FROM public.orders o WHERE o.id = p_order_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'order % does not exist', p_order_id;
    END IF;
    SELECT coalesce(sum(oi.line_total), 0), count(*)
      INTO v_actual, v_count
      FROM public.order_items oi WHERE oi.order_id = p_order_id;
    IF v_count = 0 OR v_actual <> v_expected THEN
        RAISE EXCEPTION
            'order % total % does not match order_items sum % (% rows)',
            p_order_id, v_expected, v_actual, v_count
            USING ERRCODE = '23514';
    END IF;
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_carts_guard()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.restaurant_id IS NOT NULL THEN
            RAISE EXCEPTION 'new cart must not have a restaurant assigned'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.version <> 1 THEN
            RAISE EXCEPTION 'new cart version must be 1' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id
            OR NEW.user_id IS DISTINCT FROM OLD.user_id
            OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'cart identity columns are immutable' USING ERRCODE = '23514';
        END IF;
        IF NEW.version < OLD.version THEN
            RAISE EXCEPTION 'cart version must not decrease' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        IF EXISTS (SELECT 1 FROM public.cart_items ci WHERE ci.cart_id = OLD.id) THEN
            RAISE EXCEPTION 'cannot delete a populated cart' USING ERRCODE = '23514';
        END IF;
        RETURN OLD;
    END IF;
    RETURN NULL;
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_cart_items_guard()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_cart_restaurant varchar(16);
BEGIN
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;

    SELECT c.restaurant_id INTO v_cart_restaurant
      FROM public.carts c WHERE c.id = NEW.cart_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'cart % does not exist', NEW.cart_id;
    END IF;
    IF v_cart_restaurant IS NOT NULL AND v_cart_restaurant <> NEW.restaurant_id THEN
        RAISE EXCEPTION 'cart % belongs to restaurant %, not %',
            NEW.cart_id, v_cart_restaurant, NEW.restaurant_id
            USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.dishes d
         WHERE d.id = NEW.dish_id AND d.restaurant_id = NEW.restaurant_id
    ) THEN
        RAISE EXCEPTION 'dish % does not belong to restaurant %',
            NEW.dish_id, NEW.restaurant_id
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF NEW.cart_id IS DISTINCT FROM OLD.cart_id
            OR NEW.dish_id IS DISTINCT FROM OLD.dish_id
            OR NEW.restaurant_id IS DISTINCT FROM OLD.restaurant_id
            OR NEW.name_at_add IS DISTINCT FROM OLD.name_at_add
            OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'cart item identity and approval columns are immutable'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_cart_items_sync()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_cart_id uuid := coalesce(NEW.cart_id, OLD.cart_id);
    v_count integer;
    v_distinct integer;
    v_restaurant varchar(16);
BEGIN
    SELECT count(*), count(DISTINCT ci.restaurant_id), min(ci.restaurant_id)
      INTO v_count, v_distinct, v_restaurant
      FROM public.cart_items ci
     WHERE ci.cart_id = v_cart_id;
    IF v_distinct > 1 THEN
        RAISE EXCEPTION 'cart % mixes restaurants', v_cart_id USING ERRCODE = '23514';
    END IF;
    UPDATE public.carts c
       SET restaurant_id = CASE WHEN v_count = 0 THEN NULL ELSE v_restaurant END,
           version = c.version + 1,
           updated_at = clock_timestamp()
     WHERE c.id = v_cart_id;
    RETURN NULL;
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_order_confirmations_immutable()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'order confirmations cannot be deleted' USING ERRCODE = '23514';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.user_id IS DISTINCT FROM OLD.user_id
        OR NEW.cart_id IS DISTINCT FROM OLD.cart_id
        OR NEW.restaurant_id IS DISTINCT FROM OLD.restaurant_id
        OR NEW.cart_version IS DISTINCT FROM OLD.cart_version
        OR NEW.cart_fingerprint IS DISTINCT FROM OLD.cart_fingerprint
        OR NEW.total_amount IS DISTINCT FROM OLD.total_amount
        OR NEW.currency IS DISTINCT FROM OLD.currency
        OR NEW.key_id IS DISTINCT FROM OLD.key_id
        OR NEW.token_hash IS DISTINCT FROM OLD.token_hash
        OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
        OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'confirmation snapshot columns are immutable' USING ERRCODE = '23514';
    END IF;
    IF NEW.used_at IS DISTINCT FROM OLD.used_at THEN
        IF OLD.used_at IS NOT NULL OR NEW.used_at IS NULL THEN
            RAISE EXCEPTION 'used_at may only transition once from NULL to a timestamp'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
        IF OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL THEN
            RAISE EXCEPTION 'revoked_at may only transition once from NULL to a timestamp'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF NEW.used_at IS NOT NULL AND NEW.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'a confirmation cannot be both used and revoked'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_orders_require_redeemed_confirmation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    c public.order_confirmations%ROWTYPE;
    v_fingerprint text;
BEGIN
    SELECT * INTO c FROM public.order_confirmations oc WHERE oc.id = NEW.confirmation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'confirmation % does not exist', NEW.confirmation_id;
    END IF;
    IF c.used_at IS NULL OR c.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'order requires a redeemed, unrevoked confirmation'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.confirmed_at < c.used_at OR NEW.confirmed_at > c.expires_at THEN
        RAISE EXCEPTION 'order confirmation timestamp is outside the confirmation validity window'
            USING ERRCODE = '23514';
    END IF;
    IF c.user_id <> NEW.user_id
        OR c.restaurant_id <> NEW.restaurant_id
        OR c.total_amount <> NEW.total_amount
        OR c.currency <> NEW.currency THEN
        RAISE EXCEPTION 'order does not match its confirmation ownership, restaurant or total'
            USING ERRCODE = '23514';
    END IF;
    v_fingerprint := public.cart_fingerprint(c.cart_id);
    IF v_fingerprint IS DISTINCT FROM c.cart_fingerprint THEN
        RAISE EXCEPTION 'confirmation cart fingerprint is stale'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_orders_update_guard()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.user_id IS DISTINCT FROM OLD.user_id
        OR NEW.restaurant_id IS DISTINCT FROM OLD.restaurant_id
        OR NEW.confirmation_id IS DISTINCT FROM OLD.confirmation_id
        OR NEW.total_amount IS DISTINCT FROM OLD.total_amount
        OR NEW.currency IS DISTINCT FROM OLD.currency
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at THEN
        RAISE EXCEPTION 'order snapshot columns are immutable' USING ERRCODE = '23514';
    END IF;
    IF OLD.status = 'cancelled' THEN
        RAISE EXCEPTION 'cancelled orders cannot be modified' USING ERRCODE = '23514';
    END IF;
    IF NEW.status = 'cancelled' THEN
        IF NEW.cancelled_at IS NULL OR NEW.cancelled_at < OLD.confirmed_at THEN
            RAISE EXCEPTION 'cancellation requires a valid cancelled_at timestamp'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.status <> 'confirmed' OR NEW.cancelled_at IS NOT NULL THEN
        RAISE EXCEPTION 'invalid order status transition' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_orders_delete_guard()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    RAISE EXCEPTION 'orders cannot be deleted' USING ERRCODE = '23514';
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_order_items_immutable()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    RAISE EXCEPTION 'order items are immutable' USING ERRCODE = '23514';
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_order_items_total()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    PERFORM public.assert_order_total(coalesce(NEW.order_id, OLD.order_id));
    RETURN NULL;
END
$fn$;
"""

_TRIGGERS = """
CREATE TRIGGER trg_carts_guard
    BEFORE INSERT OR UPDATE OR DELETE ON public.carts
    FOR EACH ROW EXECUTE FUNCTION public.tg_carts_guard();

CREATE TRIGGER trg_cart_items_guard
    BEFORE INSERT OR UPDATE OR DELETE ON public.cart_items
    FOR EACH ROW EXECUTE FUNCTION public.tg_cart_items_guard();

CREATE TRIGGER trg_cart_items_sync
    AFTER INSERT OR UPDATE OR DELETE ON public.cart_items
    FOR EACH ROW EXECUTE FUNCTION public.tg_cart_items_sync();

CREATE TRIGGER trg_order_confirmations_immutable
    BEFORE UPDATE OR DELETE ON public.order_confirmations
    FOR EACH ROW EXECUTE FUNCTION public.tg_order_confirmations_immutable();

CREATE TRIGGER trg_orders_require_redeemed_confirmation
    BEFORE INSERT ON public.orders
    FOR EACH ROW EXECUTE FUNCTION public.tg_orders_require_redeemed_confirmation();

CREATE TRIGGER trg_orders_update_guard
    BEFORE UPDATE ON public.orders
    FOR EACH ROW EXECUTE FUNCTION public.tg_orders_update_guard();

CREATE TRIGGER trg_orders_delete_guard
    BEFORE DELETE ON public.orders
    FOR EACH ROW EXECUTE FUNCTION public.tg_orders_delete_guard();

CREATE TRIGGER trg_order_items_immutable
    BEFORE UPDATE OR DELETE ON public.order_items
    FOR EACH ROW EXECUTE FUNCTION public.tg_order_items_immutable();

CREATE CONSTRAINT TRIGGER trg_order_items_total_check
    AFTER INSERT OR UPDATE OR DELETE ON public.order_items
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION public.tg_order_items_total();
"""

_PRIVILEGES = """
REVOKE ALL ON FUNCTION public.cart_fingerprint(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.assert_order_total(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_carts_guard() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_cart_items_guard() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_cart_items_sync() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_order_confirmations_immutable() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_orders_require_redeemed_confirmation() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_orders_update_guard() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_orders_delete_guard() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_order_items_immutable() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.tg_order_items_total() FROM PUBLIC;

GRANT SELECT ON public.restaurants, public.dishes, public.users,
    public.user_profiles, public.evaluation_intents,
    public.carts, public.cart_items, public.orders, public.order_items TO twiggy_app;
GRANT SELECT (id, user_id, cart_id, restaurant_id, cart_version, cart_fingerprint,
    total_amount, currency, key_id, expires_at, used_at, revoked_at, created_at)
    ON public.order_confirmations TO twiggy_app;
RESET ROLE;
"""


def upgrade() -> None:
    _execute(_PREFLIGHT)
    _execute(_ROLE_SETUP)

    op.drop_index("ix_order_confirmations_user_id", table_name="order_confirmations")
    op.drop_table("order_confirmations")
    op.drop_index("ix_order_items_dish_id", table_name="order_items")
    op.drop_index("ix_order_items_order_id", table_name="order_items")
    op.drop_table("order_items")
    op.drop_index("ix_orders_restaurant_id", table_name="orders")
    op.drop_index("ix_orders_user_id", table_name="orders")
    op.drop_table("orders")
    op.drop_index("ix_cart_items_dish_id", table_name="cart_items")
    op.drop_table("cart_items")

    op.add_column("carts", sa.Column("restaurant_id", sa.String(length=16), nullable=True))
    op.add_column(
        "carts", sa.Column("version", sa.Integer(), server_default="1", nullable=False)
    )
    op.create_check_constraint(
        "ck_carts_version_positive", "carts", "version >= 1"
    )
    op.create_unique_constraint("uq_carts_id_user_id", "carts", ["id", "user_id"])
    op.create_unique_constraint(
        "uq_carts_id_restaurant_id", "carts", ["id", "restaurant_id"]
    )
    op.create_foreign_key(
        "fk_carts_restaurant_id",
        "carts",
        "restaurants",
        ["restaurant_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_carts_restaurant_id", "carts", ["restaurant_id"], unique=False)

    op.create_unique_constraint(
        "uq_dishes_id_restaurant_id", "dishes", ["id", "restaurant_id"]
    )

    op.create_table(
        "cart_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id", sa.String(length=16), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("name_at_add", sa.String(length=200), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("quantity > 0", name="ck_cart_items_quantity_positive"),
        sa.CheckConstraint("unit_price >= 0", name="ck_cart_items_unit_price_non_negative"),
        sa.ForeignKeyConstraint(
            ["cart_id", "restaurant_id"],
            ["carts.id", "carts.restaurant_id"],
            name="fk_cart_items_cart_restaurant",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["dish_id", "restaurant_id"],
            ["dishes.id", "dishes.restaurant_id"],
            name="fk_cart_items_dish_restaurant",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["cart_id"], ["carts.id"], name="fk_cart_items_cart_id", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["dish_id"], ["dishes.id"], name="fk_cart_items_dish_id", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_id_dish_id"),
    )
    op.create_index("ix_cart_items_dish_id", "cart_items", ["dish_id"], unique=False)
    op.create_index("ix_cart_items_restaurant_id", "cart_items", ["restaurant_id"], unique=False)

    op.create_table(
        "order_confirmations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("cart_version", sa.Integer(), nullable=False),
        sa.Column("cart_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "cart_version >= 1", name="ck_order_confirmations_cart_version_positive"
        ),
        sa.CheckConstraint(
            "cart_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_order_confirmations_cart_fingerprint_hex",
        ),
        sa.CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'", name="ck_order_confirmations_token_hash_hex"
        ),
        sa.CheckConstraint(
            "key_id ~ '^[A-Za-z0-9_-]{1,64}$'", name="ck_order_confirmations_key_id_format"
        ),
        sa.CheckConstraint(
            "currency ~ '^[A-Z]{3}$'", name="ck_order_confirmations_currency_format"
        ),
        sa.CheckConstraint(
            "total_amount >= 0", name="ck_order_confirmations_total_amount_non_negative"
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name="ck_order_confirmations_expires_after_created"
        ),
        sa.CheckConstraint(
            "used_at IS NULL OR used_at >= created_at",
            name="ck_order_confirmations_used_after_created",
        ),
        sa.CheckConstraint(
            "revoked_at IS NULL OR revoked_at >= created_at",
            name="ck_order_confirmations_revoked_after_created",
        ),
        sa.ForeignKeyConstraint(
            ["cart_id", "user_id"],
            ["carts.id", "carts.user_id"],
            name="fk_order_confirmations_user_cart",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["cart_id", "restaurant_id"],
            ["carts.id", "carts.restaurant_id"],
            name="fk_order_confirmations_cart_restaurant",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_order_confirmations_user_id", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_order_confirmations_token_hash"),
        sa.UniqueConstraint("cart_id", "cart_version", name="uq_order_confirmations_cart_version"),
        sa.UniqueConstraint("id", "user_id", name="uq_order_confirmations_id_user_id"),
        sa.UniqueConstraint("id", "restaurant_id", name="uq_order_confirmations_id_restaurant_id"),
    )
    op.create_index(
        "ix_order_confirmations_cart_id", "order_confirmations", ["cart_id"], unique=False
    )
    op.create_index(
        "ix_order_confirmations_user_id", "order_confirmations", ["user_id"], unique=False
    )

    op.create_table(
        "orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("confirmation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="confirmed", nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('confirmed', 'cancelled')", name="ck_orders_status"),
        sa.CheckConstraint("total_amount >= 0", name="ck_orders_total_amount_non_negative"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_orders_currency_format"),
        sa.CheckConstraint(
            "(status = 'confirmed' AND cancelled_at IS NULL) "
            "OR (status = 'cancelled' AND cancelled_at IS NOT NULL)",
            name="ck_orders_cancellation_state",
        ),
        sa.ForeignKeyConstraint(
            ["confirmation_id", "user_id"],
            ["order_confirmations.id", "order_confirmations.user_id"],
            name="fk_orders_confirmation_user",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["confirmation_id", "restaurant_id"],
            ["order_confirmations.id", "order_confirmations.restaurant_id"],
            name="fk_orders_confirmation_restaurant",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_orders_user_id", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name="fk_orders_restaurant_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["confirmation_id"],
            ["order_confirmations.id"],
            name="fk_orders_confirmation_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "user_id", name="uq_orders_id_user_id"),
    )
    op.create_index("ix_orders_confirmation_id", "orders", ["confirmation_id"], unique=False)
    op.create_index("ix_orders_restaurant_id", "orders", ["restaurant_id"], unique=False)
    op.create_index("ix_orders_user_id", "orders", ["user_id"], unique=False)

    op.create_table(
        "order_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id_snapshot", sa.String(length=16), nullable=False),
        sa.Column("name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        sa.CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price_non_negative"),
        sa.CheckConstraint("line_total >= 0", name="ck_order_items_line_total_non_negative"),
        sa.CheckConstraint(
            "line_total = quantity * unit_price", name="ck_order_items_line_total_matches"
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name="fk_order_items_order_id", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_order_items_dish_id_snapshot", "order_items", ["dish_id_snapshot"], unique=False
    )
    op.create_index("ix_order_items_order_id", "order_items", ["order_id"], unique=False)

    _execute(_FUNCTIONS)
    _execute(_TRIGGERS)
    _execute(_PRIVILEGES)


def downgrade() -> None:
    op.execute("SET LOCAL ROLE twiggy_owner;")

    op.drop_table("order_items")
    op.drop_table("orders")
    op.drop_table("order_confirmations")
    op.drop_table("cart_items")

    op.drop_index("ix_carts_restaurant_id", table_name="carts")
    op.drop_constraint("fk_carts_restaurant_id", "carts", type_="foreignkey")
    op.drop_constraint("uq_carts_id_restaurant_id", "carts", type_="unique")
    op.drop_constraint("uq_carts_id_user_id", "carts", type_="unique")
    op.drop_constraint("ck_carts_version_positive", "carts", type_="check")
    op.drop_column("carts", "version")
    op.drop_column("carts", "restaurant_id")
    op.drop_constraint("uq_dishes_id_restaurant_id", "dishes", type_="unique")

    op.create_table(
        "cart_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("quantity > 0", name="ck_cart_items_quantity_positive"),
        sa.CheckConstraint("unit_price >= 0", name="ck_cart_items_unit_price_non_negative"),
        sa.ForeignKeyConstraint(
            ["cart_id"], ["carts.id"], name="fk_cart_items_cart_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["dish_id"], ["dishes.id"], name="fk_cart_items_dish_id", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_id_dish_id"),
    )
    op.create_index("ix_cart_items_dish_id", "cart_items", ["dish_id"], unique=False)

    op.create_table(
        "orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending", nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("total_amount >= 0", name="ck_orders_total_amount_non_negative"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_orders_user_id", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name="fk_orders_restaurant_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "user_id", name="uq_orders_id_user_id"),
    )
    op.create_index("ix_orders_restaurant_id", "orders", ["restaurant_id"], unique=False)
    op.create_index("ix_orders_user_id", "orders", ["user_id"], unique=False)

    op.create_table(
        "order_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id", sa.String(length=16), nullable=True),
        sa.Column("dish_id_snapshot", sa.String(length=16), nullable=False),
        sa.Column("name_snapshot", sa.String(length=200), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        sa.CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price_non_negative"),
        sa.CheckConstraint("line_total >= 0", name="ck_order_items_line_total_non_negative"),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name="fk_order_items_order_id", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["dish_id"], ["dishes.id"], name="fk_order_items_dish_id", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_items_dish_id", "order_items", ["dish_id"], unique=False)
    op.create_index("ix_order_items_order_id", "order_items", ["order_id"], unique=False)

    op.create_table(
        "order_confirmations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name="ck_order_confirmations_expires_after_created"
        ),
        sa.ForeignKeyConstraint(
            ["order_id", "user_id"],
            ["orders.id", "orders.user_id"],
            name="fk_order_confirmations_order_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_order_confirmations_user_id", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", name="uq_order_confirmations_order_id"),
        sa.UniqueConstraint("token_hash", name="uq_order_confirmations_token_hash"),
    )
    op.create_index(
        "ix_order_confirmations_user_id", "order_confirmations", ["user_id"], unique=False
    )

    _execute(
        """
        DROP TRIGGER IF EXISTS trg_carts_guard ON public.carts;
        DROP TRIGGER IF EXISTS trg_cart_items_guard ON public.cart_items;
        DROP TRIGGER IF EXISTS trg_cart_items_sync ON public.cart_items;
        DROP FUNCTION IF EXISTS public.tg_order_items_total();
        DROP FUNCTION IF EXISTS public.tg_order_items_immutable();
        DROP FUNCTION IF EXISTS public.tg_orders_delete_guard();
        DROP FUNCTION IF EXISTS public.tg_orders_update_guard();
        DROP FUNCTION IF EXISTS public.tg_orders_require_redeemed_confirmation();
        DROP FUNCTION IF EXISTS public.tg_order_confirmations_immutable();
        DROP FUNCTION IF EXISTS public.tg_cart_items_sync();
        DROP FUNCTION IF EXISTS public.tg_cart_items_guard();
        DROP FUNCTION IF EXISTS public.tg_carts_guard();
        DROP FUNCTION IF EXISTS public.assert_order_total(uuid);
        DROP FUNCTION IF EXISTS public.cart_fingerprint(uuid);
        RESET ROLE;
        """
    )
