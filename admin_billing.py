"""Local billing records; this module never contacts a payment provider."""


def init_billing(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS billing_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            amount_rials INTEGER NOT NULL CHECK (amount_rials > 0),
            status TEXT NOT NULL CHECK (status IN ('pending', 'verified', 'failed', 'refunded')),
            gateway_reference TEXT UNIQUE,
            verified_at TEXT,
            created_at TEXT NOT NULL,
            CHECK (status NOT IN ('verified', 'refunded') OR
                   (gateway_reference IS NOT NULL AND verified_at IS NOT NULL))
        )
    """)
    if "source" not in {row[1] for row in conn.execute("PRAGMA table_info(billing_payments)")}:
        conn.execute("ALTER TABLE billing_payments ADD COLUMN source TEXT NOT NULL DEFAULT 'gateway' "
                     "CHECK (source IN ('gateway', 'manual'))")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS billing_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            payment_id INTEGER UNIQUE REFERENCES billing_payments(id) ON DELETE RESTRICT,
            plan TEXT NOT NULL CHECK (plan = 'vips'),
            started_at INTEGER NOT NULL,
            ends_at INTEGER NOT NULL CHECK (ends_at > started_at),
            revoked_at INTEGER
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS billing_subscriptions_by_user
        ON billing_subscriptions(user_id, ends_at) WHERE revoked_at IS NULL
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS billing_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscription_id INTEGER NOT NULL REFERENCES billing_subscriptions(id) ON DELETE RESTRICT,
            actor TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('grant', 'revoke')),
            reason TEXT NOT NULL,
            occurred_at INTEGER NOT NULL
        )
    """)


def has_active_vips(conn, user_id, now):
    return conn.execute("""
        SELECT 1 FROM billing_subscriptions
        WHERE user_id = ? AND plan = 'vips' AND revoked_at IS NULL
          AND started_at <= ? AND ends_at > ? LIMIT 1
    """, (user_id, now, now)).fetchone() is not None


def record_manual_payment(conn, user_id, amount_rials, reference, confirmed_at):
    # Namespace manual references separately from online gateway references.
    cursor = conn.execute("""
        INSERT INTO billing_payments (user_id, amount_rials, status, source,
                                      gateway_reference, verified_at, created_at)
        VALUES (?, ?, 'verified', 'manual', ?, ?, ?)
        ON CONFLICT(gateway_reference) DO NOTHING
    """, (user_id, amount_rials, f"manual:{reference}", confirmed_at, confirmed_at))
    return cursor.lastrowid if cursor.rowcount else None


def list_billing(conn, section, before, state, page_size, now):
    if section == 'payments':
        query = """
            SELECT p.id, p.user_id, u.display_name, p.amount_rials, p.status, p.source,
                   CASE WHEN p.source = 'gateway' THEN p.gateway_reference END AS gateway_reference,
                   CASE WHEN p.source = 'manual' THEN substr(p.gateway_reference, 8) END AS manual_reference,
                   p.verified_at, p.created_at, s.id AS subscription_id
            FROM billing_payments p JOIN users u ON u.id = p.user_id
            LEFT JOIN billing_subscriptions s ON s.payment_id = p.id
        """
    elif section == 'subscriptions':
        query = """
            SELECT s.id, s.user_id, u.display_name, s.plan, s.started_at, s.ends_at,
                   s.payment_id, CASE WHEN s.revoked_at IS NOT NULL THEN 'revoked'
                       WHEN s.ends_at <= :now THEN 'expired' ELSE 'active' END AS status
            FROM billing_subscriptions s JOIN users u ON u.id = s.user_id
        """
    else:
        query = """
            SELECT id, subscription_id, actor, action, reason, occurred_at, action AS status
            FROM billing_audit
        """
    rows = conn.execute(f"""
        SELECT * FROM ({query}) WHERE (:before IS NULL OR id < :before)
            AND (:state IS NULL OR status = :state)
        ORDER BY id DESC LIMIT :limit
    """, {"before": before, "state": state, "limit": page_size + 1, "now": now}).fetchall()
    items = [dict(row) for row in rows[:page_size]]
    return {"items": items, "next_before": items[-1]["id"] if len(rows) > page_size else None}
