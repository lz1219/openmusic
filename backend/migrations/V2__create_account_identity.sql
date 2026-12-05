CREATE TABLE wanwan.account (
    id text PRIMARY KEY CHECK (id ~ '^acct_[A-Za-z0-9_-]{16,64}$'),
    email text UNIQUE CHECK (email = lower(email) AND length(email) BETWEEN 3 AND 254),
    email_verified_at_ms bigint CHECK (email_verified_at_ms > 0 AND email IS NOT NULL),
    nickname text NOT NULL DEFAULT '',
    room_user_id text UNIQUE CHECK (room_user_id ~ '^[A-Za-z0-9_-]{8,64}$'),
    password_salt text CHECK (password_salt ~ '^[0-9a-f]{32}$'),
    password_hash text CHECK (password_hash ~ '^[0-9a-f]{128}$'),
    created_at_ms bigint NOT NULL CHECK (created_at_ms >= 0),
    updated_at_ms bigint NOT NULL CHECK (updated_at_ms >= created_at_ms),
    deleted_at_ms bigint CHECK (deleted_at_ms > 0),
    deletion_pending boolean NOT NULL DEFAULT false,
    CHECK ((password_salt IS NULL) = (password_hash IS NULL)),
    CHECK (password_salt IS NULL OR email IS NOT NULL),
    CHECK (NOT deletion_pending OR deleted_at_ms IS NOT NULL),
    CHECK (deleted_at_ms IS NULL OR (email IS NULL AND password_salt IS NULL AND nickname = ''))
);

CREATE TABLE wanwan.account_identity (
    account_id text NOT NULL REFERENCES wanwan.account (id) ON DELETE CASCADE,
    provider text NOT NULL CHECK (provider IN ('github', 'linuxdo', 'wechat')),
    subject text NOT NULL CHECK (length(subject) BETWEEN 1 AND 256),
    username text NOT NULL CHECK (length(username) <= 128),
    avatar_url text NOT NULL CHECK (length(avatar_url) <= 2048),
    linked_at_ms bigint NOT NULL CHECK (linked_at_ms >= 0),
    PRIMARY KEY (account_id, provider),
    UNIQUE (provider, subject)
);
