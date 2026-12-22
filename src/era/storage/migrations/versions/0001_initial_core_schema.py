"""Initial `core` schema: Era's main knowledge/memory store on Postgres.

A direct translation of the former SQLite schema (era.storage.core_schema,
domain_schema, llm_schema, memory_policy), with Postgres-native types,
``GENERATED ALWAYS AS IDENTITY`` in place of ``AUTOINCREMENT``, a generated
``tsvector`` column + GIN index in place of the SQLite FTS5 virtual table,
and additional indexes on foreign-key-shaped lookup columns that the SQLite
schema left unindexed.

Revision ID: 0001
Revises:
Create Date: 2026-12-10
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: Sequence[str] | str | None = None
depends_on: Sequence[str] | str | None = None


def _schema() -> str:
    return op.get_context().version_table_schema or "core"


def upgrade() -> None:
    """Create every `core` table, index, trigger and seed `meta` row."""
    schema = _schema()
    op.execute(f'SET search_path TO "{schema}"')

    # ----------------------------------------------------------------- core
    op.execute("""
        CREATE TABLE authors (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('human','agent'))
        )
    """)

    op.execute("""
        CREATE TABLE reputation (          -- вес автора, раздельно по темам
            author_id TEXT NOT NULL,
            topic TEXT NOT NULL,
            score DOUBLE PRECISION NOT NULL DEFAULT 0,
            n_events INTEGER NOT NULL DEFAULT 0,
            last_at DOUBLE PRECISION NOT NULL DEFAULT 0,
            PRIMARY KEY (author_id, topic)
        )
    """)

    op.execute("""
        CREATE TABLE artifacts (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('знание','skill','tool')),
            class_key TEXT NOT NULL,                     -- класс ситуации (адрес)
            env TEXT NOT NULL,                           -- среда
            title TEXT NOT NULL,
            body TEXT NOT NULL,                          -- содержимое: факт / процедура / контракт
            preconditions TEXT NOT NULL DEFAULT '',      -- условия применимости
            version INTEGER NOT NULL DEFAULT 1,
            supersedes TEXT,                             -- id замещаемой версии (обязательно для v2+)
            author_id TEXT NOT NULL,
            status TEXT NOT NULL,                        -- новый/верифицированный/апробированный/канон/меньшинство/отклонён/карантин
            outcome_zone TEXT NOT NULL DEFAULT 'неизвестно',  -- неизвестно/успех/неудача
            valid_from DOUBLE PRECISION,                 -- окно актуальности (знания)
            valid_until DOUBLE PRECISION,
            created_at DOUBLE PRECISION NOT NULL,
            retired INTEGER NOT NULL DEFAULT 0,          -- вытеснено новой версией
            subnet_id TEXT,
            pre_json TEXT NOT NULL DEFAULT '[]',
            source_task_id TEXT,                         -- провенанс: из какой задачи родился (анти-утечка экзамена)
            origin TEXT NOT NULL DEFAULT 'опыт',         -- подтверждённый опыт или гипотеза
            beacon_json TEXT NOT NULL DEFAULT '{}',
            search_vector tsvector GENERATED ALWAYS AS (
                to_tsvector('simple', coalesce(title, '') || ' ' || coalesce(body, ''))
            ) STORED
        )
    """)

    op.execute("""
        CREATE TABLE weights (             -- три источника веса, раздельно
            artifact_id TEXT PRIMARY KEY,
            w_author DOUBLE PRECISION NOT NULL DEFAULT 0,
            w_utility DOUBLE PRECISION NOT NULL DEFAULT 0,  -- w_pra для skill/tool, w_act для знаний
            w_struct DOUBLE PRECISION NOT NULL DEFAULT 0,
            n_ok INTEGER NOT NULL DEFAULT 0,
            n_fail INTEGER NOT NULL DEFAULT 0
        )
    """)

    op.execute("""
        CREATE TABLE judgments (
            id TEXT PRIMARY KEY,
            artifact_id TEXT NOT NULL,
            judge TEXT NOT NULL,                         -- харнесс: strict/practical/context
            verdict TEXT NOT NULL CHECK (verdict IN ('принять','отклонить')),
            reason TEXT NOT NULL,
            at DOUBLE PRECISION NOT NULL,
            model TEXT NOT NULL DEFAULT ''               -- какой слаг панели вынес вердикт
        )
    """)

    op.execute("""
        CREATE TABLE agents (              -- паспорт + реестр рождения
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            env TEXT NOT NULL,
            class_key TEXT NOT NULL,
            mission TEXT NOT NULL,
            generation INTEGER NOT NULL DEFAULT 1,
            parent_id TEXT,                              -- предыдущее поколение
            breeder TEXT NOT NULL,                       -- заводчик (пользователь)
            clearances TEXT NOT NULL,                    -- json, унаследованы от заводчика
            config_json TEXT NOT NULL,                   -- срез, промпт, модель
            status TEXT NOT NULL DEFAULT 'активен',      -- активен/отозван/вытеснен
            born_at DOUBLE PRECISION NOT NULL,
            needs_rebuild INTEGER NOT NULL DEFAULT 0,
            model TEXT NOT NULL DEFAULT ''
        )
    """)

    op.execute("""
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            text TEXT NOT NULL,
            env TEXT NOT NULL,
            done_criteria TEXT NOT NULL DEFAULT '',
            class_key TEXT NOT NULL,
            class_is_new INTEGER NOT NULL DEFAULT 0,
            agent_id TEXT,
            routed INTEGER NOT NULL DEFAULT 0,           -- 1 = маршрутизировано на существующего
            status TEXT NOT NULL DEFAULT 'открыта',      -- открыта/в работе/закрыта
            result_note TEXT NOT NULL DEFAULT '',
            created_at DOUBLE PRECISION NOT NULL,
            journal TEXT NOT NULL DEFAULT '',            -- журнал работы: улики для дозревания проверки
            client TEXT NOT NULL DEFAULT '',             -- происхождение: терминал, проект, сессия
            project TEXT NOT NULL DEFAULT '',
            session TEXT NOT NULL DEFAULT '',
            result_full TEXT NOT NULL DEFAULT '',
            learning_allowed INTEGER NOT NULL DEFAULT 1
        )
    """)

    op.execute("""
        CREATE TABLE client_sessions (     -- сессии терминалов
            id TEXT PRIMARY KEY,                         -- session id шима
            client TEXT NOT NULL,                        -- originating application
            project TEXT NOT NULL DEFAULT '',
            started_at DOUBLE PRECISION NOT NULL,
            last_seen DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE borrows (             -- заимствование = транзакция чтения
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            task_id TEXT,
            artifact_ids TEXT NOT NULL,                  -- json [{id, version}]
            budget INTEGER NOT NULL,
            opened_at DOUBLE PRECISION NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL,
            closed_at DOUBLE PRECISION,
            outcome TEXT,                                -- успех/неудача/NULL
            mismatch TEXT NOT NULL DEFAULT '',           -- где разошлось при неудаче
            applied_ids TEXT NOT NULL DEFAULT '[]',      -- json: что реально применялось
            exec_steps INTEGER NOT NULL DEFAULT 0,
            exec_tokens INTEGER NOT NULL DEFAULT 0,
            exec_cost DOUBLE PRECISION NOT NULL DEFAULT 0,
            verified INTEGER,
            verify_reason TEXT NOT NULL DEFAULT '',
            learning_allowed INTEGER NOT NULL DEFAULT 1,
            practice_protocol TEXT NOT NULL DEFAULT 'legacy'
        )
    """)

    op.execute("""
        CREATE TABLE applications (        -- результат применений у артефактов
            id TEXT PRIMARY KEY,
            artifact_id TEXT NOT NULL,
            borrow_id TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            result TEXT NOT NULL CHECK (result IN ('успех','неудача')),
            note TEXT NOT NULL DEFAULT '',
            at DOUBLE PRECISION NOT NULL,
            verified INTEGER NOT NULL DEFAULT 1          -- 1 проверен / 0 заявлен
        )
    """)

    op.execute("""
        CREATE TABLE borrow_deliveries (
            borrow_id TEXT PRIMARY KEY REFERENCES borrows(id),
            payload_json TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            request_json TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE generations (         -- полигон поколений
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            prev_agent_id TEXT,
            polygon_env TEXT NOT NULL,
            score DOUBLE PRECISION NOT NULL,
            prev_score DOUBLE PRECISION,
            passed INTEGER NOT NULL,                     -- 1 = регресса нет, поколение выпущено
            detail TEXT NOT NULL,                        -- json по задачам
            at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE events (              -- сквозной журнал (аудит)
            seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            at DOUBLE PRECISION NOT NULL,
            kind TEXT NOT NULL,
            ref TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT ''
        )
    """)

    op.execute("""
        CREATE TABLE links (               -- рёбра графа памяти (для PPR)
            src TEXT NOT NULL,
            dst TEXT NOT NULL,
            rel TEXT NOT NULL,                           -- same_class/supersedes/co_borrow
            PRIMARY KEY (src, dst, rel)
        )
    """)

    op.execute("""
        CREATE TABLE artifact_relations (
            id TEXT PRIMARY KEY, src TEXT NOT NULL, src_version INTEGER NOT NULL,
            dst TEXT NOT NULL, dst_version INTEGER NOT NULL, relation TEXT NOT NULL,
            scope_json TEXT NOT NULL, evidence_json TEXT NOT NULL, state TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE polygon_tasks (       -- полигон; holdout-часть не видна эволюции харнессов
            id TEXT PRIMARY KEY,
            env TEXT NOT NULL DEFAULT 'общая',           -- метка происхождения (не фильтр)
            text TEXT NOT NULL,
            criteria TEXT NOT NULL DEFAULT '',
            must_contain TEXT NOT NULL DEFAULT '[]',     -- json список строк
            source TEXT NOT NULL DEFAULT 'ручной',       -- ручной/импорт/из-задачи
            source_task_id TEXT,
            class_key TEXT NOT NULL DEFAULT '',          -- explicit independent exam class
            active INTEGER NOT NULL DEFAULT 1,
            holdout INTEGER NOT NULL DEFAULT 0,
            created_at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE settings (            -- переопределения порогов
            key TEXT PRIMARY KEY,
            value DOUBLE PRECISION NOT NULL
        )
    """)

    # ===== профили сред и версии харнесса =====

    op.execute("""
        CREATE TABLE environments (        -- 5.x: среды репертуара
            name TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            profile TEXT NOT NULL,                       -- описание среды и границ
            axes TEXT NOT NULL DEFAULT '{}',             -- json: оси-признаки для карты (10.3)
            read_roots TEXT NOT NULL DEFAULT '[]',       -- json: корни чтения
            active INTEGER NOT NULL DEFAULT 1,
            created_at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE harnesses (           -- 5.1: один харнесс на среду,
            id TEXT PRIMARY KEY,                         -- версии = локальная эволюция 5.2
            env TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            tools TEXT NOT NULL,                         -- json: состав и ПОРЯДОК инструментов
            limits TEXT NOT NULL,                        -- json: max_steps, timeout_s, ...
            interventions TEXT NOT NULL DEFAULT '[]',    -- json: подсказки-интервенции
            status TEXT NOT NULL DEFAULT 'активен',      -- активен/кандидат/вытеснен/отклонён
            parent_id TEXT,
            polygon_score DOUBLE PRECISION,              -- счёт на полигоне среды
            created_at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE gate_requests (       -- 9.2: гейт необратимых действий
            id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            action TEXT NOT NULL,                        -- что хочет сделать агент
            kind TEXT NOT NULL,                          -- запись-вне-outputs / отправка-наружу
            status TEXT NOT NULL DEFAULT 'ожидает',      -- ожидает/разрешено/запрещено/истекло
            decided_by TEXT,
            reason TEXT NOT NULL DEFAULT '',
            created_at DOUBLE PRECISION NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL,
            decided_at DOUBLE PRECISION
        )
    """)

    op.execute("""
        CREATE TABLE subnets (             -- 7.2: под-сети маяков
            id TEXT PRIMARY KEY,
            class_key TEXT NOT NULL,
            label TEXT NOT NULL,                         -- ключ под-сети (функц. ассоциация)
            created_at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE snapshots (           -- 7.3: снимки и откат
            id TEXT PRIMARY KEY,
            note TEXT NOT NULL DEFAULT '',
            payload TEXT NOT NULL,                       -- json: статусы/веса/retired на момент
            created_at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE llm_calls (        -- ярус 2: usage и cost вызовов
            id TEXT PRIMARY KEY,
            at DOUBLE PRECISION NOT NULL,
            tier TEXT NOT NULL,                          -- strong/fast
            model TEXT NOT NULL,
            purpose TEXT NOT NULL DEFAULT '',            -- маркер вызова ([СБОРКА]...)
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            cost DOUBLE PRECISION NOT NULL DEFAULT 0     -- USD из usage OpenRouter
        )
    """)

    op.execute("""
        CREATE TABLE metric_snapshots ( -- динамика метрик (heartbeat)
            id TEXT PRIMARY KEY,
            at DOUBLE PRECISION NOT NULL,
            payload TEXT NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE mindset (             -- 10.1: конституция FA, версии
            id TEXT PRIMARY KEY,
            part TEXT NOT NULL,                          -- head / envs / access
            body TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'действует',    -- действует/предложение/архив
            proposed_by TEXT NOT NULL DEFAULT 'user',
            rationale TEXT NOT NULL DEFAULT '',
            created_at DOUBLE PRECISION NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE meta (                -- версия схемы и служебное
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE autonomy_namespace (  -- era.storage.core_memory.bind_namespace
            id INTEGER PRIMARY KEY CHECK(id=1),
            namespace TEXT NOT NULL
        )
    """)

    op.execute("CREATE INDEX idx_art_class ON artifacts (class_key, status, retired)")
    # Ingest equality lookup; the title predicate keeps this out of class_hub scans.
    op.execute("CREATE INDEX idx_art_live_title_class ON artifacts (title, class_key) WHERE retired=0 AND title IS NOT NULL")
    op.execute("CREATE INDEX idx_art_env ON artifacts (env)")
    op.execute("CREATE INDEX idx_app_art ON applications (artifact_id)")
    op.execute("CREATE INDEX idx_artifacts_search ON artifacts USING GIN (search_vector)")

    # Lookup columns used throughout era.storage without any covering index
    # in the original SQLite schema (reviewed against every WHERE/JOIN in
    # era/storage and era/experience/era/hosts).
    op.execute("CREATE INDEX idx_borrows_agent ON borrows (agent_id)")
    op.execute("CREATE INDEX idx_borrows_task ON borrows (task_id)")
    op.execute("CREATE INDEX idx_applications_agent ON applications (agent_id)")
    op.execute("CREATE INDEX idx_applications_borrow ON applications (borrow_id)")
    op.execute("CREATE INDEX idx_tasks_agent ON tasks (agent_id)")
    op.execute("CREATE INDEX idx_tasks_class ON tasks (class_key)")
    op.execute("CREATE INDEX idx_generations_agent ON generations (agent_id)")
    op.execute("CREATE INDEX idx_generations_prev_agent ON generations (prev_agent_id)")
    op.execute("CREATE INDEX idx_links_dst_rel ON links (dst, rel)")
    op.execute("CREATE INDEX idx_events_ref_kind ON events (ref, kind)")
    op.execute("CREATE INDEX idx_judgments_artifact ON judgments (artifact_id)")
    op.execute("CREATE INDEX idx_agents_env_status ON agents (env, status)")
    op.execute("CREATE INDEX idx_harnesses_env_status ON harnesses (env, status)")
    op.execute("CREATE INDEX idx_polygon_tasks_env_active ON polygon_tasks (env, active)")
    op.execute("CREATE INDEX idx_mindset_part_status ON mindset (part, status)")

    # ----------------------------------------------------------- operations
    op.execute("""
        CREATE TABLE operations (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, logical_key TEXT NOT NULL UNIQUE,
            payload_hash TEXT NOT NULL, payload TEXT NOT NULL,
            state TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'accepted',
            data TEXT NOT NULL DEFAULT '{}', result TEXT NOT NULL DEFAULT '{}',
            error TEXT NOT NULL DEFAULT '{}', owner TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL
        )
    """)
    op.execute("CREATE INDEX idx_operations_state_owner ON operations (state, owner)")

    op.execute("""
        CREATE TABLE publication_holds (
            operation_id TEXT PRIMARY KEY REFERENCES operations(id),
            proof TEXT NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE predispatch_report_holds (
            operation_id TEXT PRIMARY KEY,
            logical_key TEXT NOT NULL UNIQUE,
            proof TEXT NOT NULL
        )
    """)

    # ------------------------------------------------------------ experience
    op.execute("""
        CREATE TABLE experience_uploads (
            id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, task_id TEXT NOT NULL,
            document_id TEXT NOT NULL, complete INTEGER NOT NULL DEFAULT 0,
            raw_chars INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT '', raw_manifest_sha256 TEXT NOT NULL DEFAULT '',
            part_count INTEGER NOT NULL DEFAULT 0, created_at DOUBLE PRECISION NOT NULL,
            UNIQUE(agent_id,task_id,document_id)
        )
    """)
    op.execute("""
        CREATE TABLE experience_parts (
            upload_id TEXT NOT NULL REFERENCES experience_uploads(id),
            part_index INTEGER NOT NULL, raw_chars INTEGER NOT NULL,
            raw_sha256 TEXT NOT NULL, text TEXT NOT NULL, final INTEGER NOT NULL,
            PRIMARY KEY(upload_id,part_index)
        )
    """)
    op.execute("""
        CREATE TABLE experience_documents (
            artifact_id TEXT PRIMARY KEY REFERENCES artifacts(id), version INTEGER NOT NULL,
            chars INTEGER NOT NULL, sha256 TEXT NOT NULL, sections_json TEXT NOT NULL,
            admission_json TEXT NOT NULL
        )
    """)
    op.execute("""
        CREATE FUNCTION experience_document_changed() RETURNS trigger AS $$
        BEGIN
            UPDATE experience_documents SET sha256='' WHERE artifact_id = OLD.id;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER experience_document_changed
        AFTER UPDATE OF body, version ON artifacts
        FOR EACH ROW
        WHEN (OLD.version IS DISTINCT FROM NEW.version OR OLD.body IS DISTINCT FROM NEW.body)
        EXECUTE FUNCTION experience_document_changed()
    """)
    op.execute("""
        CREATE TABLE addressed_experience_sources (
            id TEXT PRIMARY KEY, body TEXT NOT NULL, sha256 TEXT NOT NULL,
            class_key TEXT NOT NULL, env TEXT NOT NULL, author_id TEXT NOT NULL,
            task_id TEXT NOT NULL, admission_json TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE addressed_experience_sections (
            artifact_id TEXT PRIMARY KEY REFERENCES artifacts(id), source_id TEXT NOT NULL,
            part_index INTEGER NOT NULL, start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL,
            sha256 TEXT NOT NULL, metadata_json TEXT NOT NULL, dependencies_json TEXT NOT NULL,
            UNIQUE(source_id,part_index)
        )
    """)
    op.execute("""
        CREATE TABLE addressed_source_staging (
            binding TEXT PRIMARY KEY, source_sha256 TEXT NOT NULL,
            body TEXT NOT NULL, operation_id TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL
        )
    """)
    op.execute("CREATE INDEX idx_experience_sections_source ON addressed_experience_sections (source_id)")

    # --------------------------------------------------------------- practice
    op.execute("""
        CREATE TABLE application_reports (
            id TEXT PRIMARY KEY, borrow_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
            artifact_version INTEGER NOT NULL, content_sha256 TEXT NOT NULL,
            agent_id TEXT NOT NULL, protocol TEXT NOT NULL, report_json TEXT NOT NULL,
            report_sha256 TEXT NOT NULL, result TEXT NOT NULL, coverage DOUBLE PRECISION NOT NULL,
            fulfilled_fraction DOUBLE PRECISION, verification TEXT NOT NULL, verify_reason TEXT NOT NULL DEFAULT '',
            learning_allowed INTEGER NOT NULL, created_at DOUBLE PRECISION NOT NULL,
            UNIQUE(borrow_id, artifact_id)
        )
    """)
    op.execute("CREATE INDEX idx_addressed_artifact ON application_reports(artifact_id, verification)")
    op.execute("CREATE INDEX idx_application_reports_agent ON application_reports(agent_id)")

    # -------------------------------------------------------------- provenance
    op.execute("""
        CREATE TABLE derivation_sources (
            derived_id TEXT NOT NULL, source_id TEXT NOT NULL, source_version INTEGER NOT NULL,
            source_sha256 TEXT NOT NULL, obligations_json TEXT NOT NULL, scope_json TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL, PRIMARY KEY(derived_id,source_id)
        )
    """)
    op.execute("""
        CREATE TABLE derivation_reviews (
            id TEXT PRIMARY KEY, derived_id TEXT NOT NULL, source_id TEXT NOT NULL,
            state TEXT NOT NULL, reason TEXT NOT NULL, affected_json TEXT NOT NULL,
            scope_json TEXT NOT NULL, resolution_json TEXT NOT NULL DEFAULT '{}', created_at DOUBLE PRECISION NOT NULL
        )
    """)
    op.execute("CREATE INDEX idx_derivation_source ON derivation_sources(source_id)")
    op.execute("CREATE INDEX idx_derivation_reviews_derived_state ON derivation_reviews(derived_id, state)")
    op.execute("""
        CREATE TABLE derivation_source_snapshots (
            derived_id TEXT NOT NULL, source_id TEXT NOT NULL, source_json TEXT NOT NULL,
            PRIMARY KEY(derived_id,source_id)
        )
    """)

    # --------------------------------------------------------------- lifecycle
    op.execute("""
        CREATE TABLE trajectory_records (
            report_id TEXT PRIMARY KEY, borrow_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
            payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE lifecycle_reviews (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, target_id TEXT NOT NULL,
            payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL, state TEXT NOT NULL,
            result_json TEXT NOT NULL DEFAULT '{}', operation_id TEXT NOT NULL DEFAULT '', created_at DOUBLE PRECISION NOT NULL
        )
    """)
    op.execute("CREATE INDEX idx_lifecycle_reviews_state ON lifecycle_reviews(state)")
    op.execute("""
        CREATE TABLE lifecycle_restrictions (
            review_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, scope_json TEXT NOT NULL,
            artifact_revision TEXT NOT NULL, reason TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL
        )
    """)
    op.execute("CREATE INDEX idx_lifecycle_restrictions_artifact ON lifecycle_restrictions(artifact_id)")

    # -------------------------------------------------------------- trajectory
    op.execute("""
        CREATE TABLE trajectory_plans (
            id TEXT PRIMARY KEY, borrow_id TEXT NOT NULL, revision_id TEXT NOT NULL,
            plan_json TEXT NOT NULL, plan_sha256 TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL, UNIQUE(borrow_id,revision_id)
        )
    """)
    op.execute("""
        CREATE TABLE trajectory_observations (
            id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, event_id TEXT NOT NULL,
            payload_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL, observed_at DOUBLE PRECISION NOT NULL,
            -- Surrogate insertion-order tie-break; SQLite used the implicit rowid for this.
            rowid BIGINT GENERATED ALWAYS AS IDENTITY,
            UNIQUE(plan_id,event_id)
        )
    """)
    op.execute("CREATE INDEX idx_trajectory_observations_plan_time ON trajectory_observations(plan_id, observed_at)")

    # ----------------------------------------------------------- memory policy
    op.execute("""
        CREATE TABLE application_verifications (
            report_id TEXT PRIMARY KEY REFERENCES application_reports(id),
            policy_version TEXT NOT NULL, verdict TEXT NOT NULL,
            evidence_sha256 TEXT NOT NULL, verifier TEXT NOT NULL,
            receipt_json TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL
        )
    """)

    # ------------------------------------------------------------- llm_schema
    op.execute("""
        CREATE TABLE llm_attempts (
            id TEXT PRIMARY KEY, call_id TEXT NOT NULL, attempt INTEGER NOT NULL,
            task_id TEXT NOT NULL DEFAULT '', execution_id TEXT NOT NULL DEFAULT '',
            operation_id TEXT NOT NULL DEFAULT '', borrow_id TEXT NOT NULL DEFAULT '',
            request_id TEXT NOT NULL DEFAULT '', phase TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT '',
            started_at DOUBLE PRECISION NOT NULL, finished_at DOUBLE PRECISION, elapsed_s DOUBLE PRECISION,
            status TEXT NOT NULL DEFAULT 'started', error_type TEXT NOT NULL DEFAULT '',
            status_code INTEGER, net_loss INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER, completion_tokens INTEGER, cost_usd DOUBLE PRECISION,
            token_reservation INTEGER NOT NULL DEFAULT 0,
            UNIQUE(call_id, attempt)
        )
    """)
    op.execute("CREATE INDEX idx_llm_attempts_task ON llm_attempts(task_id, execution_id)")
    op.execute("CREATE INDEX idx_llm_attempts_operation ON llm_attempts(operation_id, phase)")

    # --------------------------------------------------------------------- meta
    op.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '1')")
    # era.storage.memory_policy.MEMORY_POLICY, json.dumps(..., sort_keys=True).
    # Kept as a literal here (not imported) so this migration's output never
    # drifts if the Python-side policy constant changes after release.
    op.execute(
        "INSERT INTO meta(key, value) VALUES ('memory_policy', "
        '\'{"author_prior": 0.5, "condensation_min_coapplications": 3, "default_protocol": "addressed-v1", '
        '"negative": "independent_causal_verification", "positive": "independent_verification", '
        '"practice": "era-practice-verified-both-v2", "r4": "preserve_admitted_source_no_unearned_practice_credit", '
        '"schema": "era-memory-policy-v2", "unknown": "unscored"}\')'
    )


_TABLES = (
    "application_verifications",
    "trajectory_observations",
    "trajectory_plans",
    "lifecycle_restrictions",
    "lifecycle_reviews",
    "trajectory_records",
    "derivation_source_snapshots",
    "derivation_reviews",
    "derivation_sources",
    "application_reports",
    "addressed_source_staging",
    "addressed_experience_sections",
    "addressed_experience_sources",
    "experience_documents",
    "experience_parts",
    "experience_uploads",
    "predispatch_report_holds",
    "publication_holds",
    "operations",
    "meta",
    "autonomy_namespace",
    "mindset",
    "metric_snapshots",
    "llm_calls",
    "llm_attempts",
    "snapshots",
    "subnets",
    "gate_requests",
    "harnesses",
    "environments",
    "settings",
    "polygon_tasks",
    "artifact_relations",
    "links",
    "events",
    "generations",
    "borrow_deliveries",
    "applications",
    "borrows",
    "client_sessions",
    "tasks",
    "agents",
    "judgments",
    "weights",
    "artifacts",
    "reputation",
    "authors",
)


def downgrade() -> None:
    """Drop every table and function this revision created.

    Leaves the schema itself (and Alembic's own version table inside it) in
    place; dropping only the objects this revision created.
    """
    schema = _schema()
    op.execute(f'SET search_path TO "{schema}"')
    for table in _TABLES:
        op.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
    op.execute("DROP FUNCTION IF EXISTS experience_document_changed() CASCADE")
