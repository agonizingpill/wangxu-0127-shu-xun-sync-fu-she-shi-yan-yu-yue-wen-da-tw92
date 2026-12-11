-- 咨询话题持久记忆与交接班窗口派单台账（束询 · 预约问答）。
-- 060: 重复“它呢”等指问必须一直继承最初的主题问题；
--      原咨询号下的未结事项、窗口归属、交接与晚到办结在此落账。

ALTER TABLE booking_dialogue ADD COLUMN topic_question TEXT;

CREATE TABLE IF NOT EXISTS booking_windows (
    code TEXT PRIMARY KEY CHECK(length(code) BETWEEN 1 AND 80),
    label TEXT NOT NULL CHECK(length(label) BETWEEN 1 AND 80),
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
    priority INTEGER NOT NULL CHECK(priority BETWEEN 1 AND 100000),
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS booking_matter_catalog (
    policy TEXT NOT NULL CHECK(length(policy) BETWEEN 1 AND 80),
    edition INTEGER NOT NULL CHECK(edition>0),
    section TEXT NOT NULL CHECK(length(section) BETWEEN 1 AND 80),
    matter_key TEXT NOT NULL CHECK(length(matter_key) BETWEEN 1 AND 80),
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
    window_code TEXT NOT NULL REFERENCES booking_windows(code),
    priority INTEGER NOT NULL CHECK(priority BETWEEN 1 AND 100000),
    PRIMARY KEY (policy, edition, section)
);

CREATE TABLE IF NOT EXISTS consultation_matters (
    consultation TEXT NOT NULL CHECK(length(consultation) BETWEEN 1 AND 80),
    matter_key TEXT NOT NULL CHECK(length(matter_key) BETWEEN 1 AND 80),
    section TEXT CHECK(section IS NULL OR length(section) BETWEEN 1 AND 80),
    title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
    window_code TEXT NOT NULL REFERENCES booking_windows(code),
    proposal TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','completed')),
    owner TEXT NOT NULL DEFAULT '交班人' CHECK(length(owner) BETWEEN 1 AND 120),
    source_question TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT,
    completion_note TEXT,
    completion_ref TEXT,
    PRIMARY KEY (consultation, matter_key)
);

CREATE INDEX IF NOT EXISTS consultation_matters_lookup
    ON consultation_matters(consultation, status, window_code);

CREATE TABLE IF NOT EXISTS consultation_handovers (
    consultation TEXT PRIMARY KEY CHECK(length(consultation) BETWEEN 1 AND 80),
    handover_key TEXT UNIQUE CHECK(handover_key IS NULL OR length(handover_key) BETWEEN 1 AND 120),
    from_person TEXT NOT NULL CHECK(length(from_person) BETWEEN 1 AND 120),
    to_person TEXT NOT NULL CHECK(length(to_person) BETWEEN 1 AND 120),
    status TEXT NOT NULL DEFAULT 'handed_over' CHECK(status IN ('handed_over','closed')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    retries INTEGER NOT NULL DEFAULT 0 CHECK(retries >= 0)
);

CREATE TABLE IF NOT EXISTS handover_assignments (
    id INTEGER PRIMARY KEY,
    consultation TEXT NOT NULL CHECK(length(consultation) BETWEEN 1 AND 80),
    matter_key TEXT NOT NULL CHECK(length(matter_key) BETWEEN 1 AND 80),
    window_code TEXT NOT NULL REFERENCES booking_windows(code),
    assignee TEXT NOT NULL CHECK(length(assignee) BETWEEN 1 AND 120),
    assignment_role TEXT NOT NULL CHECK(assignment_role IN ('successor','handover')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (consultation, matter_key)
);

CREATE INDEX IF NOT EXISTS handover_assignments_consultation
    ON handover_assignments(consultation, assignment_role);
