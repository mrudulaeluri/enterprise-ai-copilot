"""Create the ops schema with customers, orders and refunds.

copilot_app gets no access here. The rules that limit which rows and columns each role
may read come in a later migration, and until then the API must not read any of it.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA ops")
    # New schemas are closed to other users by default. This states it explicitly.
    op.execute("REVOKE ALL ON SCHEMA ops FROM PUBLIC")

    op.execute("""
        CREATE TABLE ops.customers (
            id            integer PRIMARY KEY,
            name          text NOT NULL UNIQUE,
            tier          text NOT NULL CHECK (tier IN ('standard', 'key')),
            city          text NOT NULL,
            state         text NOT NULL CHECK (state ~ '^[A-Z]{2}$'),
            contact_email text NOT NULL UNIQUE,
            created_at    timestamptz NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE ops.orders (
            id              integer PRIMARY KEY,
            order_number    text NOT NULL UNIQUE,
            customer_id     integer NOT NULL REFERENCES ops.customers (id),
            service         text NOT NULL CHECK (service IN ('economy', 'standard', 'express')),
            status          text NOT NULL
                            CHECK (status IN ('pending', 'in_transit', 'delivered', 'cancelled')),
            freight_cents   integer NOT NULL CHECK (freight_cents > 0),
            surcharge_cents integer NOT NULL CHECK (surcharge_cents >= 0),
            price_cents     integer NOT NULL,
            cost_cents      integer NOT NULL CHECK (cost_cents > 0),
            ordered_at      timestamptz NOT NULL,
            promised_at     timestamptz NOT NULL,
            shipped_at      timestamptz,
            delivered_at    timestamptz,
            cancelled_at    timestamptz,
            CONSTRAINT orders_price_adds_up
                CHECK (price_cents = freight_cents + surcharge_cents),
            CONSTRAINT orders_dates_in_order CHECK (
                promised_at > ordered_at
                AND shipped_at > ordered_at
                AND delivered_at > shipped_at
                AND cancelled_at > ordered_at
            ),
            CONSTRAINT orders_dates_match_status CHECK (
                (shipped_at IS NOT NULL) = (status IN ('in_transit', 'delivered'))
                AND (delivered_at IS NOT NULL) = (status = 'delivered')
                AND (cancelled_at IS NOT NULL) = (status = 'cancelled')
            )
        )
    """)
    op.execute("COMMENT ON COLUMN ops.orders.price_cents IS 'What the customer pays'")
    op.execute("COMMENT ON COLUMN ops.orders.cost_cents IS 'Internal cost, restricted'")
    op.execute("CREATE INDEX orders_customer_ordered ON ops.orders (customer_id, ordered_at)")
    op.execute("CREATE INDEX orders_ordered ON ops.orders (ordered_at)")
    op.execute("CREATE INDEX orders_status ON ops.orders (status)")

    op.execute("""
        CREATE TABLE ops.refunds (
            id           integer PRIMARY KEY,
            order_id     integer NOT NULL REFERENCES ops.orders (id),
            amount_cents integer NOT NULL CHECK (amount_cents > 0),
            reason       text NOT NULL CHECK (
                reason IN ('late_delivery', 'damaged_freight', 'missing_freight', 'billing_error')
            ),
            status       text NOT NULL CHECK (status IN ('pending', 'approved', 'rejected')),
            requested_at timestamptz NOT NULL,
            decided_at   timestamptz,
            CONSTRAINT refunds_dates_in_order CHECK (decided_at > requested_at),
            CONSTRAINT refunds_decision_matches_status
                CHECK ((decided_at IS NULL) = (status = 'pending'))
        )
    """)
    op.execute("CREATE INDEX refunds_order ON ops.refunds (order_id)")
    op.execute("CREATE INDEX refunds_status ON ops.refunds (status)")


def downgrade() -> None:
    op.execute("DROP TABLE ops.refunds, ops.orders, ops.customers")
    op.execute("DROP SCHEMA ops")
