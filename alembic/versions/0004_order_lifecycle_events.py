"""Additive order lifecycle events, immutable eval profiles, and atomic commerce API."""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_order_lifecycle_events"
down_revision: str | None = "0003_cart_order_write_api"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_API_FUNCTION_SIGNATURES = (
    "public.provision_eval_user(text, jsonb, text, integer)",
    "public.advance_order_lifecycle(uuid, uuid, text)",
    "public.cancel_order_before_preparing(uuid, uuid, timestamptz)",
    "public.redeem_confirmation_with_policy(uuid, varchar, varchar, uuid)",
)
_TRIGGER_FUNCTION_SIGNATURES = (
    "public.tg_orders_lifecycle_init()",
    "public.tg_user_profiles_immutable()",
)
_ALL_FUNCTION_SIGNATURES = _API_FUNCTION_SIGNATURES + _TRIGGER_FUNCTION_SIGNATURES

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


_PREFLIGHT = """
DO $$
BEGIN
    IF current_setting('server_version_num')::integer / 10000 <> 16 THEN
        RAISE EXCEPTION 'P2 0004 requires PostgreSQL 16; server is %',
            current_setting('server_version');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_owner')
        OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_app') THEN
        RAISE EXCEPTION 'P2 0004 blocker: required roles are missing';
    END IF;
    IF pg_catalog.pg_has_role('twiggy_app', 'twiggy_owner', 'MEMBER') THEN
        RAISE EXCEPTION 'P2 0004 blocker: twiggy_app must not be a member of twiggy_owner';
    END IF;
END $$;
"""

_BACKFILL = """
INSERT INTO public.order_lifecycle_events (id, order_id, user_id, step, status, created_at)
SELECT gen_random_uuid(), o.id, o.user_id, 1, 'PLACED', o.confirmed_at
  FROM public.orders o;
"""

_FUNCTIONS = """
CREATE OR REPLACE FUNCTION public.tg_orders_lifecycle_init()
RETURNS trigger
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    INSERT INTO public.order_lifecycle_events (id, order_id, user_id, step, status, created_at)
    VALUES (gen_random_uuid(), NEW.id, NEW.user_id, 1, 'PLACED', NEW.confirmed_at);
    RETURN NEW;
END
$fn$;

CREATE OR REPLACE FUNCTION public.tg_user_profiles_immutable()
RETURNS trigger
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
    RAISE EXCEPTION 'P2: user profile is immutable' USING ERRCODE = '23514';
    RETURN NULL;
END
$fn$;

CREATE TRIGGER trg_orders_lifecycle_init
AFTER INSERT ON public.orders
FOR EACH ROW EXECUTE FUNCTION public.tg_orders_lifecycle_init();

CREATE TRIGGER trg_user_profiles_immutable
BEFORE UPDATE ON public.user_profiles
FOR EACH ROW EXECUTE FUNCTION public.tg_user_profiles_immutable();

CREATE OR REPLACE FUNCTION public.provision_eval_user(
    p_diet text,
    p_allergens jsonb,
    p_city text,
    p_budget integer DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_user_id uuid := gen_random_uuid();
    v_profile_id integer;
    v_allergen text;
BEGIN
    IF p_diet IS NULL OR p_diet NOT IN ('veg', 'jain', 'eggetarian', 'nonveg') THEN
        RAISE EXCEPTION 'P2: invalid eval diet' USING ERRCODE = '22023';
    END IF;
    IF p_city IS NULL OR p_city NOT IN ('Bengaluru', 'Chennai', 'Delhi',
        'Hyderabad', 'Mumbai', 'Pune') THEN
        RAISE EXCEPTION 'P2: invalid eval city' USING ERRCODE = '22023';
    END IF;
    IF p_budget IS NOT NULL AND p_budget <= 0 THEN
        RAISE EXCEPTION 'P2: invalid eval budget' USING ERRCODE = '22023';
    END IF;
    IF p_allergens IS NULL OR jsonb_typeof(p_allergens) <> 'array' THEN
        RAISE EXCEPTION 'P2: invalid eval allergens' USING ERRCODE = '22023';
    END IF;
    FOR v_allergen IN SELECT jsonb_array_elements_text(p_allergens) LOOP
        IF v_allergen NOT IN ('dairy', 'egg', 'gluten', 'peanut',
            'shellfish', 'soy', 'tree_nut') THEN
            RAISE EXCEPTION 'P2: invalid eval allergen %', v_allergen USING ERRCODE = '22023';
        END IF;
    END LOOP;
    INSERT INTO public.users (id) VALUES (v_user_id);
    INSERT INTO public.user_profiles (user_id, diet, allergens, city, budget)
    VALUES (v_user_id, p_diet, p_allergens, p_city, p_budget)
    RETURNING id INTO v_profile_id;
    RETURN jsonb_build_object(
        'user_id', v_user_id,
        'profile_id', v_profile_id,
        'diet', p_diet,
        'allergens', p_allergens,
        'city', p_city,
        'budget', p_budget
    );
END
$fn$;

CREATE OR REPLACE FUNCTION public.advance_order_lifecycle(
    p_user_id uuid,
    p_order_id uuid,
    p_target_status text
)
RETURNS jsonb
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_order public.orders%ROWTYPE;
    v_current_status text;
    v_current_step integer;
    v_expected_status text;
    v_result jsonb;
BEGIN
    IF p_target_status IS NULL
        OR p_target_status NOT IN ('ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED') THEN
        RAISE EXCEPTION 'P2: invalid lifecycle target status' USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_order
      FROM public.orders o
     WHERE o.id = p_order_id AND o.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: order not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    IF v_order.status <> 'confirmed' THEN
        RAISE EXCEPTION 'P2: order cannot be cancelled' USING ERRCODE = 'P0002';
    END IF;

    SELECT e.status, e.step INTO v_current_status, v_current_step
      FROM public.order_lifecycle_events e
     WHERE e.order_id = p_order_id
     ORDER BY e.step DESC
     LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: order lifecycle state missing' USING ERRCODE = 'P0002';
    END IF;

    v_expected_status := CASE v_current_status
        WHEN 'PLACED' THEN 'ACCEPTED'
        WHEN 'ACCEPTED' THEN 'PREPARING'
        WHEN 'PREPARING' THEN 'OUT_FOR_DELIVERY'
        WHEN 'OUT_FOR_DELIVERY' THEN 'DELIVERED'
        ELSE NULL
    END;
    IF v_expected_status IS NULL OR v_expected_status <> p_target_status THEN
        RAISE EXCEPTION 'P2: invalid lifecycle transition from % to %',
            v_current_status, p_target_status USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.order_lifecycle_events (id, order_id, user_id, step, status)
    VALUES (gen_random_uuid(), p_order_id, p_user_id, v_current_step + 1, p_target_status);

    v_result := public.get_order(p_user_id, p_order_id);
    RETURN v_result || jsonb_build_object(
        'lifecycle_status', p_target_status,
        'lifecycle_step', v_current_step + 1
    );
END
$fn$;

CREATE OR REPLACE FUNCTION public.cancel_order_before_preparing(
    p_user_id uuid,
    p_order_id uuid,
    p_cancelled_at timestamptz DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_order public.orders%ROWTYPE;
    v_lifecycle text;
BEGIN
    SELECT * INTO v_order
      FROM public.orders o
     WHERE o.id = p_order_id AND o.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: order not found or not owned by user' USING ERRCODE = 'P0002';
    END IF;
    IF v_order.status <> 'confirmed' THEN
        RAISE EXCEPTION 'P2: order cannot be cancelled' USING ERRCODE = 'P0002';
    END IF;
    SELECT e.status INTO v_lifecycle
      FROM public.order_lifecycle_events e
     WHERE e.order_id = p_order_id
     ORDER BY e.step DESC
     LIMIT 1;
    IF coalesce(v_lifecycle, 'PLACED') NOT IN ('PLACED', 'ACCEPTED') THEN
        RAISE EXCEPTION 'P2: order cannot be cancelled' USING ERRCODE = 'P0002';
    END IF;
    PERFORM public.cancel_order(p_user_id, p_order_id, p_cancelled_at);
    RETURN public.get_order(p_user_id, p_order_id)
        || jsonb_build_object('lifecycle_status', coalesce(v_lifecycle, 'PLACED'));
END
$fn$;

CREATE OR REPLACE FUNCTION public.redeem_confirmation_with_policy(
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
    v_profile public.user_profiles%ROWTYPE;
    v_preview jsonb;
    v_violation text;
BEGIN
    SELECT oc.cart_id INTO v_cart_id
      FROM public.order_confirmations oc
      WHERE oc.id = p_confirmation_id
        AND oc.user_id = p_user_id
        AND oc.key_id = p_key_id
        AND oc.token_hash = p_token_hash
        AND oc.used_at IS NULL
        AND oc.revoked_at IS NULL
        AND oc.expires_at > clock_timestamp();
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END IF;

    PERFORM 1 FROM public.carts c
      WHERE c.id = v_cart_id AND c.user_id = p_user_id
        FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: invalid or expired confirmation' USING ERRCODE = 'P0002';
    END IF;

    SELECT * INTO v_profile
      FROM public.user_profiles up
     WHERE up.user_id = p_user_id
       FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'P2: user profile is missing' USING ERRCODE = 'P0002';
    END IF;

    v_preview := public.cart_preview(p_user_id, v_cart_id);

    SELECT CASE
        WHEN EXISTS (
            SELECT 1
              FROM jsonb_array_elements(v_preview->'items') AS it
              JOIN public.dishes d
                ON d.id = it->>'dish_id'
             WHERE (v_profile.diet = 'veg' AND d.veg_type <> 'veg')
                OR (v_profile.diet = 'jain' AND (d.veg_type <> 'veg' OR NOT d.jain_friendly))
                OR (v_profile.diet = 'eggetarian' AND d.veg_type NOT IN ('veg', 'egg'))
        ) THEN 'diet'
        WHEN EXISTS (
            SELECT 1
              FROM jsonb_array_elements(v_preview->'items') AS it
              JOIN public.dishes d
                ON d.id = it->>'dish_id'
             WHERE EXISTS (
                 SELECT 1
                   FROM jsonb_array_elements_text(v_profile.allergens) AS pa(a)
                   JOIN jsonb_array_elements_text(d.allergens) AS da(a)
                     ON da.a = pa.a
             )
        ) THEN 'allergen'
        WHEN v_profile.budget IS NOT NULL
             AND (v_preview->>'total_amount')::numeric(10, 2) > v_profile.budget THEN 'budget'
        ELSE NULL
    END INTO v_violation;

    IF v_violation IS NOT NULL THEN
        RAISE EXCEPTION 'P2: cart policy violation (%)', v_violation USING ERRCODE = '23514';
    END IF;

    RETURN public.redeem_confirmation(p_confirmation_id, p_key_id, p_token_hash, p_user_id);
END
$fn$;
"""

_PRIVILEGES = """
REVOKE ALL ON TABLE public.order_lifecycle_events FROM PUBLIC;
GRANT SELECT ON public.order_lifecycle_events TO twiggy_app;
REVOKE INSERT, UPDATE, DELETE ON public.users, public.user_profiles FROM twiggy_app, PUBLIC;
""" + "\n".join(
    f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC;"
    for signature in _ALL_FUNCTION_SIGNATURES
) + "\n" + "\n".join(
    f"GRANT EXECUTE ON FUNCTION {signature} TO twiggy_app;"
    for signature in _API_FUNCTION_SIGNATURES
) + "\nRESET ROLE;\n"


def upgrade() -> None:
    _execute(_PREFLIGHT)
    _execute("SET LOCAL ROLE twiggy_owner;")
    op.create_table(
        "order_lifecycle_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED')",
            name="ck_order_lifecycle_events_status",
        ),
        sa.ForeignKeyConstraint(
            ["order_id", "user_id"],
            ["orders.id", "orders.user_id"],
            name="fk_order_lifecycle_events_order_user",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", "step", name="uq_order_lifecycle_events_order_step"),
        sa.UniqueConstraint("order_id", "status", name="uq_order_lifecycle_events_order_status"),
    )
    _execute(_BACKFILL)
    _execute(_FUNCTIONS)
    _execute(_PRIVILEGES)


def downgrade() -> None:
    _execute("SET LOCAL ROLE twiggy_owner;")
    _execute(
        "DROP TRIGGER IF EXISTS trg_orders_lifecycle_init ON public.orders;\n"
        "DROP TRIGGER IF EXISTS trg_user_profiles_immutable ON public.user_profiles;\n"
        + "\n".join(
            f"REVOKE EXECUTE ON FUNCTION {signature} FROM twiggy_app;"
            for signature in _API_FUNCTION_SIGNATURES
        )
        + "\n"
        + "\n".join(
            f"DROP FUNCTION IF EXISTS {signature};"
            for signature in reversed(_ALL_FUNCTION_SIGNATURES)
        )
    )
    op.drop_table("order_lifecycle_events")
    _execute("RESET ROLE;")
