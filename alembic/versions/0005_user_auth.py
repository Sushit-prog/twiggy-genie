"""Add signup/login credentials via a locked-down table and hardened SQL functions."""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_user_auth"
down_revision: str | None = "0004_order_lifecycle_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTION_SIGNATURES = (
    "public.register_user(text, text, text, jsonb, text, text, integer)",
    "public.get_user_auth_by_email(text)",
)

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


_PREFLIGHT = r"""
DO $$
BEGIN
    IF current_setting('server_version_num')::integer / 10000 <> 16 THEN
        RAISE EXCEPTION 'M1 0005 requires PostgreSQL 16; server is %',
            current_setting('server_version');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_owner')
        OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_app') THEN
        RAISE EXCEPTION 'M1 0005 blocker: required roles are missing';
    END IF;
    IF pg_catalog.pg_has_role('twiggy_app', 'twiggy_owner', 'MEMBER') THEN
        RAISE EXCEPTION 'M1 0005 blocker: twiggy_app must not be a member of twiggy_owner';
    END IF;
END $$;
"""

_FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION public.register_user(
    p_email text,
    p_password_hash text,
    p_diet text,
    p_allergens jsonb,
    p_city text,
    p_address text,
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
    IF p_email IS NULL OR length(p_email) < 3 OR length(p_email) > 320
       OR p_email <> lower(trim(p_email))
       OR p_email !~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$' THEN
        RAISE EXCEPTION 'P2: invalid email' USING ERRCODE = '22023';
    END IF;
    IF p_password_hash IS NULL OR length(p_password_hash) < 32
       OR length(p_password_hash) > 256 OR NOT starts_with(p_password_hash, 'scrypt$') THEN
        RAISE EXCEPTION 'P2: invalid credential hash' USING ERRCODE = '22023';
    END IF;
    IF p_diet IS NULL OR p_diet NOT IN ('veg', 'jain', 'eggetarian', 'nonveg') THEN
        RAISE EXCEPTION 'P2: invalid profile diet' USING ERRCODE = '22023';
    END IF;
    IF p_city IS NULL OR p_city NOT IN ('Bengaluru', 'Chennai', 'Delhi',
        'Hyderabad', 'Mumbai', 'Pune') THEN
        RAISE EXCEPTION 'P2: invalid profile city' USING ERRCODE = '22023';
    END IF;
    IF p_address IS NULL OR length(trim(p_address)) < 3 OR length(trim(p_address)) > 500 THEN
        RAISE EXCEPTION 'P2: invalid profile address' USING ERRCODE = '22023';
    END IF;
    IF p_budget IS NOT NULL AND p_budget <= 0 THEN
        RAISE EXCEPTION 'P2: invalid profile budget' USING ERRCODE = '22023';
    END IF;
    IF p_allergens IS NULL OR jsonb_typeof(p_allergens) <> 'array' THEN
        RAISE EXCEPTION 'P2: invalid profile allergens' USING ERRCODE = '22023';
    END IF;
    FOR v_allergen IN SELECT jsonb_array_elements_text(p_allergens) LOOP
        IF v_allergen NOT IN ('dairy', 'egg', 'gluten', 'peanut',
            'shellfish', 'soy', 'tree_nut') THEN
            RAISE EXCEPTION 'P2: invalid profile allergen %', v_allergen USING ERRCODE = '22023';
        END IF;
    END LOOP;
    IF EXISTS (SELECT 1 FROM public.user_credentials c WHERE c.email = p_email) THEN
        RAISE EXCEPTION 'P2: email already registered' USING ERRCODE = '23505';
    END IF;

    INSERT INTO public.users (id) VALUES (v_user_id);
    INSERT INTO public.user_credentials (user_id, email, password_hash)
    VALUES (v_user_id, p_email, p_password_hash);
    INSERT INTO public.user_profiles (user_id, diet, allergens, city, address, budget)
    VALUES (v_user_id, p_diet, p_allergens, p_city, trim(p_address), p_budget)
    RETURNING id INTO v_profile_id;
    RETURN jsonb_build_object(
        'user_id', v_user_id,
        'profile_id', v_profile_id,
        'email', p_email,
        'diet', p_diet,
        'allergens', p_allergens,
        'city', p_city,
        'address', trim(p_address),
        'budget', p_budget
    );
END
$fn$;

CREATE OR REPLACE FUNCTION public.get_user_auth_by_email(p_email text)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    v_user_id uuid;
    v_email text;
    v_password_hash text;
BEGIN
    IF p_email IS NULL THEN
        RETURN NULL;
    END IF;
    SELECT u.id, c.email, c.password_hash
      INTO v_user_id, v_email, v_password_hash
      FROM public.user_credentials c
      JOIN public.users u ON u.id = c.user_id
     WHERE c.email = lower(trim(p_email));
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    RETURN jsonb_build_object(
        'user_id', v_user_id,
        'email', v_email,
        'password_hash', v_password_hash
    );
END
$fn$;
"""

_PRIVILEGES = (
    "REVOKE ALL ON TABLE public.user_credentials FROM PUBLIC;\n"
    "REVOKE INSERT, UPDATE, DELETE ON public.users, public.user_profiles "
    "FROM twiggy_app, PUBLIC;\n"
    + "\n".join(f"REVOKE ALL ON FUNCTION {sig} FROM PUBLIC;" for sig in _FUNCTION_SIGNATURES)
    + "\n"
    + "\n".join(f"GRANT EXECUTE ON FUNCTION {sig} TO twiggy_app;" for sig in _FUNCTION_SIGNATURES)
    + "\nRESET ROLE;\n"
)


def upgrade() -> None:
    _execute(_PREFLIGHT)
    _execute("SET LOCAL ROLE twiggy_owner;")
    op.add_column("user_profiles", sa.Column("address", sa.String(length=500), nullable=True))
    op.create_table(
        "user_credentials",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=256), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_user_credentials_user_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id"),
        sa.UniqueConstraint("email", name="uq_user_credentials_email"),
    )
    _execute(_FUNCTIONS)
    _execute(_PRIVILEGES)


def downgrade() -> None:
    _execute("SET LOCAL ROLE twiggy_owner;")
    _execute(
        "\n".join(
            f"REVOKE EXECUTE ON FUNCTION {sig} FROM twiggy_app;" for sig in _FUNCTION_SIGNATURES
        )
        + "\n"
        + "\n".join(f"REVOKE ALL ON FUNCTION {sig} FROM PUBLIC;" for sig in _FUNCTION_SIGNATURES)
        + "\n"
        + "\n".join(f"DROP FUNCTION IF EXISTS {sig};" for sig in reversed(_FUNCTION_SIGNATURES))
    )
    op.drop_table("user_credentials")
    op.drop_column("user_profiles", "address")
    _execute("RESET ROLE;")
