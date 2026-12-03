-- Business key: user_id,thread_id,user_message_id
CREATE TABLE IF NOT EXISTS {agent_turn_results} (
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `user_message_id` LONGTEXT NOT NULL,
    `result_json` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id_user_message_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`user_message_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_thread_id_user_message_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: document_id,part
CREATE TABLE IF NOT EXISTS {chunks} (
    `document_id` LONGTEXT NOT NULL,
    `part` BIGINT NOT NULL,
    `text` LONGTEXT,
    `vector` LONGTEXT DEFAULT (NULL),
    `signature` LONGTEXT DEFAULT (NULL),
    `parent_id` LONGTEXT,
    `page_start` BIGINT,
    `page_end` BIGINT,
    `char_start` BIGINT,
    `char_end` BIGINT,
    `heading_path` LONGTEXT,
    `kind` LONGTEXT,
    `chunker_version` LONGTEXT,
    `warnings` LONGTEXT DEFAULT ('[]'),
    `source_spans` LONGTEXT DEFAULT ('[]'),
    `heading_sources` LONGTEXT DEFAULT ('[]'),
    `summary_title` LONGTEXT,
    `previous_chunk` LONGTEXT,
    `next_chunk` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_document_id_part` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`document_id`), HEX(`part`)),256))) STORED INVISIBLE,
    INDEX `chunks_parent` (`parent_id`(32)),
    UNIQUE (`uniq_document_id_part`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: input_id
CREATE TABLE IF NOT EXISTS {conversation_inputs} (
    `input_id` LONGTEXT NOT NULL,
    `user_id` VARCHAR(255) NOT NULL,
    `session_id` LONGTEXT NOT NULL,
    `command_id` LONGTEXT NOT NULL,
    `body` LONGTEXT NOT NULL,
    `mode` LONGTEXT NOT NULL,
    `state` LONGTEXT NOT NULL,
    `target_run_id` LONGTEXT NOT NULL,
    `target_job_id` LONGTEXT NOT NULL,
    `created` DOUBLE NOT NULL,
    `error` LONGTEXT NOT NULL DEFAULT (''),
    `resolved_mode` LONGTEXT NOT NULL DEFAULT (''),
    `waiting_run_id` LONGTEXT NOT NULL DEFAULT (''),
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_command_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`command_id`)),256))) STORED INVISIBLE,
    `uniq_input_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`input_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_command_id`),
    UNIQUE (`uniq_input_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {documents} (
    `id` LONGTEXT NOT NULL,
    `title` LONGTEXT,
    `content` LONGTEXT,
    `source` LONGTEXT,
    `digest` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {episodes} (
    `id` LONGTEXT NOT NULL,
    `scope` LONGTEXT,
    `text` LONGTEXT,
    `created_at` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,session_id,run_id,position
CREATE TABLE IF NOT EXISTS {execution_trace} (
    `user_id` VARCHAR(255) NOT NULL,
    `session_id` LONGTEXT NOT NULL,
    `run_id` LONGTEXT NOT NULL,
    `position` BIGINT NOT NULL,
    `payload` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_session_id_run_id_position` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`session_id`), HEX(`run_id`), HEX(`position`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_session_id_run_id_position`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {knowledge_contexts} (
    `id` LONGTEXT NOT NULL,
    `document_id` LONGTEXT,
    `title` LONGTEXT,
    `content` LONGTEXT,
    `page_start` BIGINT,
    `page_end` BIGINT,
    `heading_path` LONGTEXT,
    `kind` LONGTEXT,
    `source_spans` LONGTEXT,
    `chunker_version` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`)),256))) STORED INVISIBLE,
    INDEX `knowledge_contexts_document` (`document_id`(32)),
    UNIQUE (`uniq_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: document_id
CREATE TABLE IF NOT EXISTS {knowledge_imports} (
    `document_id` LONGTEXT NOT NULL,
    `fingerprint` LONGTEXT,
    `version` LONGTEXT,
    `state` LONGTEXT,
    `error` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_document_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`document_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_document_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,project_id,thread_id,character_id,snapshot_id
CREATE TABLE IF NOT EXISTS {knowledge_read_snapshots} (
    `user_id` VARCHAR(255) NOT NULL,
    `project_id` LONGTEXT NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `character_id` LONGTEXT NOT NULL,
    `snapshot_id` LONGTEXT NOT NULL,
    `payload` LONGTEXT,
    `vector` LONGTEXT,
    `signature` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_project_id_thread_id_character_id_snapshot_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`project_id`), HEX(`thread_id`), HEX(`character_id`), HEX(`snapshot_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_project_id_thread_id_character_id_snapshot_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,thread_id
CREATE TABLE IF NOT EXISTS {lab_conversation_imports} (
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_thread_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: seq
CREATE TABLE IF NOT EXISTS {lab_conversation_messages} (
    `seq` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `message_id` LONGTEXT NOT NULL,
    `role` LONGTEXT NOT NULL,
    `content` LONGTEXT NOT NULL,
    `in_reply_to` LONGTEXT,
    `speaker_id` LONGTEXT NOT NULL DEFAULT (''),
    `source_json` LONGTEXT NOT NULL DEFAULT (''),
    `uniq_user_id_thread_id_in_reply_to` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(IF(`in_reply_to` IS NULL, NULL, CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`in_reply_to`))),256))) STORED INVISIBLE,
    `uniq_user_id_thread_id_message_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`message_id`)),256))) STORED INVISIBLE,
    INDEX `lab_conversation_scope_seq` (`user_id`, `thread_id`(32), `seq`),
    UNIQUE (`uniq_user_id_thread_id_in_reply_to`),
    UNIQUE (`uniq_user_id_thread_id_message_id`),
    CHECK (role IN ('user', 'assistant'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,event_id
CREATE TABLE IF NOT EXISTS {lab_learning_events} (
    `user_id` VARCHAR(255) NOT NULL,
    `event_id` LONGTEXT NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `archive_id` VARCHAR(255) NOT NULL,
    `attempt_id` LONGTEXT NOT NULL,
    `message_id` LONGTEXT NOT NULL,
    `plan_id` VARCHAR(255) NOT NULL,
    `stage_id` LONGTEXT NOT NULL,
    `stage_index` BIGINT NOT NULL,
    `status` LONGTEXT NOT NULL DEFAULT ('pending'),
    `created_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_attempt_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`attempt_id`)),256))) STORED INVISIBLE,
    `uniq_user_id_event_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`event_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_attempt_id`),
    UNIQUE (`uniq_user_id_event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,archive_id
CREATE TABLE IF NOT EXISTS {lab_practice_bindings} (
    `user_id` VARCHAR(255) NOT NULL,
    `archive_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `message_id` LONGTEXT NOT NULL,
    `plan_id` VARCHAR(255) NOT NULL,
    `stage_id` LONGTEXT NOT NULL,
    `stage_index` BIGINT NOT NULL,
    `plan_revision` BIGINT NOT NULL,
    `reference_answer` LONGTEXT NOT NULL,
    `rubric` LONGTEXT NOT NULL,
    `track_progress` BIGINT NOT NULL DEFAULT 1,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    UNIQUE (`user_id`, `archive_id`),
    FOREIGN KEY (`user_id`, `archive_id`) REFERENCES {practice_archives} (`user_id`, `archive_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,event_id
CREATE TABLE IF NOT EXISTS {lab_progress_evidence} (
    `user_id` VARCHAR(255) NOT NULL,
    `event_id` LONGTEXT NOT NULL,
    `plan_id` VARCHAR(255) NOT NULL,
    `stage_id` LONGTEXT NOT NULL,
    `stage_index` BIGINT NOT NULL,
    `archive_id` VARCHAR(255) NOT NULL,
    `attempt_id` LONGTEXT NOT NULL,
    `record_id` BIGINT NOT NULL,
    `data` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_event_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`event_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,operation_id
CREATE TABLE IF NOT EXISTS {lab_workflow_receipts} (
    `user_id` VARCHAR(255) NOT NULL,
    `operation_id` LONGTEXT NOT NULL,
    `fingerprint` LONGTEXT NOT NULL,
    `result` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_operation_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`operation_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_operation_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {learning_observations} (
    `id` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    `user_id` VARCHAR(255) NOT NULL,
    `message_id` LONGTEXT NOT NULL,
    `topic_key` LONGTEXT NOT NULL,
    `kind` LONGTEXT NOT NULL,
    `quote` LONGTEXT NOT NULL,
    `observation` LONGTEXT NOT NULL,
    `review_preference` LONGTEXT,
    `record_id` BIGINT,
    `created_at` LONGTEXT NOT NULL,
    `receipt` LONGTEXT NOT NULL,
    `uniq_user_id_message_id_topic_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`message_id`), HEX(`topic_key`)),256))) STORED INVISIBLE,
    INDEX `learning_observation_topic` (`user_id`, `topic_key`(32), `id`),
    UNIQUE (`uniq_user_id_message_id_topic_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {learning_records} (
    `id` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    `user_id` VARCHAR(255) NOT NULL,
    `topic` LONGTEXT NOT NULL,
    `topic_key` LONGTEXT NOT NULL,
    `status` LONGTEXT NOT NULL,
    `detail` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    INDEX `learning_user_topic` (`user_id`, `topic_key`(32), `id`),
    CHECK (status IN ('learning','review','understood'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {library_materials} (
    `id` LONGTEXT NOT NULL,
    `name` LONGTEXT NOT NULL,
    `filename` LONGTEXT NOT NULL,
    `format` LONGTEXT NOT NULL,
    `source_sha256` LONGTEXT NOT NULL,
    `status` LONGTEXT NOT NULL,
    `error` LONGTEXT NOT NULL DEFAULT (''),
    `progress` LONGTEXT NOT NULL DEFAULT ('{}'),
    `receipt` LONGTEXT NOT NULL DEFAULT ('{}'),
    `run_id` LONGTEXT NOT NULL DEFAULT (''),
    `run_owner` LONGTEXT NOT NULL DEFAULT (''),
    `archived` BIGINT NOT NULL DEFAULT 0,
    `created` DOUBLE NOT NULL,
    `updated` DOUBLE NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_source_sha256` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`source_sha256`)),256))) STORED INVISIBLE,
    `uniq_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_source_sha256`),
    UNIQUE (`uniq_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: project_id,material_id
CREATE TABLE IF NOT EXISTS {library_references} (
    `project_id` LONGTEXT NOT NULL,
    `material_id` LONGTEXT NOT NULL,
    `created` DOUBLE NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_project_id_material_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`project_id`), HEX(`material_id`)),256))) STORED INVISIBLE,
    INDEX `library_references_material` (`material_id`(32)),
    UNIQUE (`uniq_project_id_material_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {memories} (
    `id` LONGTEXT NOT NULL,
    `scope` LONGTEXT,
    `key` LONGTEXT,
    `content` LONGTEXT,
    `kind` LONGTEXT,
    `quote` LONGTEXT,
    `source_id` LONGTEXT,
    `updated_at` LONGTEXT,
    `revoked` BIGINT DEFAULT 0,
    `version` BIGINT NOT NULL DEFAULT 1,
    `projection` LONGTEXT NOT NULL DEFAULT ('relevant'),
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_scope_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(IF(`scope` IS NULL OR `key` IS NULL, NULL, CONCAT_WS(':', HEX(`scope`), HEX(`key`))),256))) STORED INVISIBLE,
    `uniq_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_scope_key`),
    UNIQUE (`uniq_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: scope,source_hash
CREATE TABLE IF NOT EXISTS {memory_layer_runs} (
    `scope` LONGTEXT NOT NULL,
    `source_hash` LONGTEXT NOT NULL,
    `status` LONGTEXT NOT NULL,
    `error_type` LONGTEXT,
    `updated_at` DOUBLE NOT NULL,
    `attempts` BIGINT NOT NULL DEFAULT 1,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_scope_source_hash` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`scope`), HEX(`source_hash`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_scope_source_hash`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: derived_id,memory_id
CREATE TABLE IF NOT EXISTS {memory_layer_sources} (
    `derived_id` LONGTEXT NOT NULL,
    `memory_id` LONGTEXT NOT NULL,
    `source_version` BIGINT NOT NULL,
    `source_digest` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_derived_id_memory_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`derived_id`), HEX(`memory_id`)),256))) STORED INVISIBLE,
    INDEX `memory_layer_source_memory` (`memory_id`(32)),
    UNIQUE (`uniq_derived_id_memory_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {memory_layers} (
    `id` LONGTEXT NOT NULL,
    `layer` LONGTEXT NOT NULL,
    `scope` LONGTEXT NOT NULL,
    `topic` LONGTEXT NOT NULL,
    `title` LONGTEXT NOT NULL,
    `content` LONGTEXT NOT NULL,
    `version` BIGINT NOT NULL,
    `source_hash` LONGTEXT NOT NULL,
    `status` LONGTEXT NOT NULL,
    `updated_at` DOUBLE NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_layer_scope_topic` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`layer`), HEX(`scope`), HEX(`topic`)),256))) STORED INVISIBLE,
    `uniq_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_layer_scope_topic`),
    UNIQUE (`uniq_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: revision_id
CREATE TABLE IF NOT EXISTS {memory_revisions} (
    `revision_id` LONGTEXT NOT NULL,
    `memory_id` LONGTEXT NOT NULL,
    `scope` LONGTEXT NOT NULL,
    `key` LONGTEXT NOT NULL,
    `operation` LONGTEXT NOT NULL,
    `before_content` LONGTEXT,
    `after_content` LONGTEXT,
    `quote` LONGTEXT,
    `source_id` LONGTEXT NOT NULL,
    `version` BIGINT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `before_projection` LONGTEXT,
    `after_projection` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_revision_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`revision_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_revision_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: run_key
CREATE TABLE IF NOT EXISTS {memory_update_runs} (
    `run_key` LONGTEXT NOT NULL,
    `source_id` LONGTEXT NOT NULL,
    `original_sha256` LONGTEXT NOT NULL,
    `receipt` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_run_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`run_key`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_run_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: memory_id,signature
CREATE TABLE IF NOT EXISTS {memory_vectors} (
    `memory_id` LONGTEXT NOT NULL,
    `version` BIGINT,
    `signature` LONGTEXT NOT NULL,
    `digest` LONGTEXT,
    `vector` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_memory_id_signature` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`memory_id`), HEX(`signature`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_memory_id_signature`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: key
CREATE TABLE IF NOT EXISTS {meta} (
    `key` LONGTEXT NOT NULL,
    `value` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`key`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id,part
CREATE TABLE IF NOT EXISTS {note_chunks} (
    `id` LONGTEXT NOT NULL,
    `part` BIGINT NOT NULL,
    `text` LONGTEXT,
    `vector` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_id_part` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`), HEX(`part`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_id_part`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {note_documents} (
    `id` LONGTEXT NOT NULL,
    `digest` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,archive_id
CREATE TABLE IF NOT EXISTS {practice_archives} (
    `user_id` VARCHAR(255) NOT NULL,
    `archive_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `source_key` LONGTEXT NOT NULL,
    `question` LONGTEXT NOT NULL,
    `topic` LONGTEXT NOT NULL,
    `status` LONGTEXT NOT NULL,
    `assessment` LONGTEXT NOT NULL DEFAULT ('{}'),
    `end_reason` LONGTEXT NOT NULL DEFAULT (''),
    `created_at` LONGTEXT NOT NULL,
    `updated_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id_source_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`source_key`)),256))) STORED INVISIBLE,
    INDEX `practice_owner_recent` (`user_id`, `created_at`(32)),
    UNIQUE (`uniq_user_id_thread_id_source_key`),
    UNIQUE (`user_id`, `archive_id`),
    CHECK (status IN ('waiting','assessed','closed','cancelled','replaced'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,attempt_id
CREATE TABLE IF NOT EXISTS {practice_attempts} (
    `user_id` VARCHAR(255) NOT NULL,
    `archive_id` VARCHAR(255) NOT NULL,
    `attempt_id` LONGTEXT NOT NULL,
    `source_key` LONGTEXT NOT NULL,
    `attempt_number` BIGINT NOT NULL,
    `answer` LONGTEXT NOT NULL,
    `status` LONGTEXT NOT NULL,
    `feedback` LONGTEXT NOT NULL DEFAULT (''),
    `assessment` LONGTEXT NOT NULL DEFAULT ('{}'),
    `created_at` LONGTEXT NOT NULL,
    `updated_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_archive_id_source_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`archive_id`), HEX(`source_key`)),256))) STORED INVISIBLE,
    `uniq_user_id_attempt_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`attempt_id`)),256))) STORED INVISIBLE,
    UNIQUE (`user_id`, `archive_id`, `attempt_number`),
    UNIQUE (`uniq_user_id_archive_id_source_key`),
    UNIQUE (`uniq_user_id_attempt_id`),
    FOREIGN KEY (`user_id`, `archive_id`) REFERENCES {practice_archives} (`user_id`, `archive_id`),
    CHECK (status IN ('pending','assessed','failed'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {practice_entries} (
    `id` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    `user_id` VARCHAR(255) NOT NULL,
    `archive_id` VARCHAR(255) NOT NULL,
    `source_key` LONGTEXT NOT NULL,
    `kind` LONGTEXT NOT NULL,
    `role` LONGTEXT NOT NULL,
    `text` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `uniq_user_id_archive_id_source_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`archive_id`), HEX(`source_key`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_archive_id_source_key`),
    FOREIGN KEY (`user_id`, `archive_id`) REFERENCES {practice_archives} (`user_id`, `archive_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {project_tasks} (
    `id` LONGTEXT NOT NULL,
    `title` LONGTEXT,
    `status` LONGTEXT,
    `detail` LONGTEXT,
    `due` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,project_id
CREATE TABLE IF NOT EXISTS {projects} (
    `user_id` VARCHAR(255) NOT NULL,
    `project_id` LONGTEXT NOT NULL,
    `name` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `updated_at` LONGTEXT NOT NULL,
    `storage_path` LONGTEXT NOT NULL DEFAULT (''),
    `storage_key` LONGTEXT NOT NULL DEFAULT (''),
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_project_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`project_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_project_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,thread_id,message_id
CREATE TABLE IF NOT EXISTS {public_message_bindings} (
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `message_id` LONGTEXT NOT NULL,
    `kind` LONGTEXT NOT NULL,
    `session_id` LONGTEXT NOT NULL,
    `position` BIGINT NOT NULL,
    `role` LONGTEXT NOT NULL,
    `in_reply_to` LONGTEXT,
    `speaker_id` LONGTEXT NOT NULL DEFAULT (''),
    `result_json` LONGTEXT,
    `text_sha256` LONGTEXT NOT NULL DEFAULT (''),
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_kind_session_id_position` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`kind`), HEX(`session_id`), HEX(`position`)),256))) STORED INVISIBLE,
    `uniq_user_id_thread_id_in_reply_to` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(IF(`in_reply_to` IS NULL, NULL, CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`in_reply_to`))),256))) STORED INVISIBLE,
    `uniq_user_id_thread_id_message_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`message_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_kind_session_id_position`),
    UNIQUE (`uniq_user_id_thread_id_in_reply_to`),
    UNIQUE (`uniq_user_id_thread_id_message_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: lane,ref,call_id
CREATE TABLE IF NOT EXISTS {receipts} (
    `lane` LONGTEXT NOT NULL,
    `ref` LONGTEXT NOT NULL,
    `call_id` LONGTEXT NOT NULL,
    `body` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_lane_ref_call_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`lane`), HEX(`ref`), HEX(`call_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_lane_ref_call_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,resource_type,resource_id,part
CREATE TABLE IF NOT EXISTS {record_search_chunks} (
    `user_id` VARCHAR(255) NOT NULL,
    `resource_type` LONGTEXT NOT NULL,
    `resource_id` LONGTEXT NOT NULL,
    `part` BIGINT NOT NULL,
    `text` LONGTEXT NOT NULL,
    `source_version` LONGTEXT NOT NULL,
    `vector` LONGTEXT,
    `signature` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_resource_type_resource_id_part` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`resource_type`), HEX(`resource_id`), HEX(`part`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_resource_type_resource_id_part`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: seq
CREATE TABLE IF NOT EXISTS {record_search_runs} (
    `seq` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `search_id` LONGTEXT NOT NULL,
    `resource_type` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `payload` LONGTEXT NOT NULL,
    `uniq_search_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`search_id`)),256))) STORED INVISIBLE,
    INDEX `record_search_scope` (`user_id`, `thread_id`(32), `seq`),
    UNIQUE (`uniq_search_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,thread_id,search_id,signature
CREATE TABLE IF NOT EXISTS {record_search_vectors} (
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `search_id` LONGTEXT NOT NULL,
    `signature` LONGTEXT NOT NULL,
    `digest` LONGTEXT,
    `vector` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id_search_id_signature` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`search_id`), HEX(`signature`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_thread_id_search_id_signature`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: store_id,alias_path
CREATE TABLE IF NOT EXISTS {resource_aliases} (
    `store_id` LONGTEXT NOT NULL,
    `alias_path` LONGTEXT NOT NULL,
    `sha256` LONGTEXT NOT NULL,
    `storage_mode` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_store_id_alias_path` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`store_id`), HEX(`alias_path`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_store_id_alias_path`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: store_id,sha256
CREATE TABLE IF NOT EXISTS {resource_objects} (
    `store_id` LONGTEXT NOT NULL,
    `sha256` LONGTEXT NOT NULL,
    `size` BIGINT NOT NULL,
    `object_path` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_store_id_sha256` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`store_id`), HEX(`sha256`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_store_id_sha256`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: attempt_id
CREATE TABLE IF NOT EXISTS {resume_attempts} (
    `attempt_id` LONGTEXT NOT NULL,
    `job_id` LONGTEXT NOT NULL,
    `command_id` LONGTEXT NOT NULL,
    `run_id` LONGTEXT NOT NULL,
    `status` LONGTEXT NOT NULL,
    `started` DOUBLE NOT NULL,
    `ended` DOUBLE,
    `usage` LONGTEXT,
    `result` LONGTEXT,
    `input_text` LONGTEXT NOT NULL DEFAULT (''),
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_job_id_command_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`job_id`), HEX(`command_id`)),256))) STORED INVISIBLE,
    `uniq_attempt_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`attempt_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_job_id_command_id`),
    UNIQUE (`uniq_attempt_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: job_id,key
CREATE TABLE IF NOT EXISTS {resume_checkpoints} (
    `job_id` LONGTEXT NOT NULL,
    `key` LONGTEXT NOT NULL,
    `value` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_job_id_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`job_id`), HEX(`key`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_job_id_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: job_id
CREATE TABLE IF NOT EXISTS {resume_jobs} (
    `job_id` LONGTEXT NOT NULL,
    `user_id` VARCHAR(255) NOT NULL,
    `session_id` LONGTEXT NOT NULL,
    `project_id` LONGTEXT NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `original_text` LONGTEXT NOT NULL,
    `origin_message_id` LONGTEXT NOT NULL,
    `parent_id` LONGTEXT,
    `revision` BIGINT NOT NULL,
    `status` LONGTEXT NOT NULL,
    `created` DOUBLE NOT NULL,
    `updated` DOUBLE NOT NULL,
    `extra` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_job_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`job_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_job_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: id
CREATE TABLE IF NOT EXISTS {review_reminders} (
    `id` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    `user_id` VARCHAR(255) NOT NULL,
    `operation_key` LONGTEXT NOT NULL,
    `topic` LONGTEXT NOT NULL,
    `due_at` LONGTEXT NOT NULL,
    `status` LONGTEXT NOT NULL DEFAULT ('scheduled'),
    `created_at` LONGTEXT NOT NULL,
    `uniq_user_id_operation_key` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`operation_key`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_operation_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: project,name
CREATE TABLE IF NOT EXISTS {servers} (
    `project` LONGTEXT NOT NULL,
    `name` LONGTEXT NOT NULL,
    `record` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_project_name` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`project`), HEX(`name`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_project_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,session_id,attachment_id
CREATE TABLE IF NOT EXISTS {session_attachments} (
    `user_id` VARCHAR(255) NOT NULL,
    `session_id` LONGTEXT NOT NULL,
    `position` BIGINT NOT NULL,
    `attachment_id` LONGTEXT NOT NULL,
    `name` LONGTEXT NOT NULL,
    `content` LONGTEXT NOT NULL,
    `size` BIGINT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_session_id_attachment_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`session_id`), HEX(`attachment_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_session_id_attachment_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,session_id,position
CREATE TABLE IF NOT EXISTS {session_messages} (
    `user_id` VARCHAR(255) NOT NULL,
    `session_id` LONGTEXT NOT NULL,
    `position` BIGINT NOT NULL,
    `role` LONGTEXT NOT NULL,
    `text` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `image_ref` LONGTEXT NOT NULL DEFAULT (''),
    `delivery_json` LONGTEXT NOT NULL DEFAULT ('{}'),
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_session_id_position` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`session_id`), HEX(`position`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_session_id_position`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id
CREATE TABLE IF NOT EXISTS {session_selection} (
    `user_id` VARCHAR(255) NOT NULL,
    `session_id` LONGTEXT NOT NULL,
    `updated_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    UNIQUE (`user_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,session_id
CREATE TABLE IF NOT EXISTS {sessions} (
    `user_id` VARCHAR(255) NOT NULL,
    `session_id` LONGTEXT NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `title` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `updated_at` LONGTEXT NOT NULL,
    `archived` BIGINT NOT NULL DEFAULT 0,
    `executor` LONGTEXT NOT NULL DEFAULT ('multi'),
    `title_custom` BIGINT NOT NULL DEFAULT 0,
    `project_id` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`)),256))) STORED INVISIBLE,
    `uniq_user_id_session_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`session_id`)),256))) STORED INVISIBLE,
    INDEX `sessions_by_project` (`user_id`, `project_id`(32), `updated_at`(32)),
    UNIQUE (`uniq_user_id_thread_id`),
    UNIQUE (`uniq_user_id_session_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,side_id,position
CREATE TABLE IF NOT EXISTS {side_messages} (
    `user_id` VARCHAR(255) NOT NULL,
    `side_id` LONGTEXT NOT NULL,
    `position` BIGINT NOT NULL,
    `role` LONGTEXT NOT NULL,
    `text` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_side_id_position` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`side_id`), HEX(`position`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_side_id_position`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,side_id,quote_id
CREATE TABLE IF NOT EXISTS {side_quotes} (
    `user_id` VARCHAR(255) NOT NULL,
    `side_id` LONGTEXT NOT NULL,
    `quote_id` LONGTEXT NOT NULL,
    `source_position` BIGINT NOT NULL,
    `quote` LONGTEXT NOT NULL,
    `source_excerpt` LONGTEXT NOT NULL,
    `source_question` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_side_id_quote_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`side_id`), HEX(`quote_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_side_id_quote_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,side_id
CREATE TABLE IF NOT EXISTS {side_threads} (
    `user_id` VARCHAR(255) NOT NULL,
    `side_id` LONGTEXT NOT NULL,
    `parent_session_id` LONGTEXT NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `created_at` LONGTEXT NOT NULL,
    `updated_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`)),256))) STORED INVISIBLE,
    `uniq_user_id_parent_session_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`parent_session_id`)),256))) STORED INVISIBLE,
    `uniq_user_id_side_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`side_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_thread_id`),
    UNIQUE (`uniq_user_id_parent_session_id`),
    UNIQUE (`uniq_user_id_side_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: name,revision
CREATE TABLE IF NOT EXISTS {skill_versions} (
    `name` LONGTEXT NOT NULL,
    `revision` BIGINT NOT NULL,
    `markdown` LONGTEXT NOT NULL,
    `roles` LONGTEXT NOT NULL,
    `digest` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_name_revision` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`name`), HEX(`revision`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_name_revision`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,thread_id,event_id
CREATE TABLE IF NOT EXISTS {study_plan_events} (
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `event_id` LONGTEXT NOT NULL,
    `result` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id_event_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`event_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_thread_id_event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,thread_id,event_id
CREATE TABLE IF NOT EXISTS {study_plan_focus_events} (
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `event_id` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id_event_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`), HEX(`event_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_thread_id_event_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,archive_id
CREATE TABLE IF NOT EXISTS {study_plan_practices} (
    `user_id` VARCHAR(255) NOT NULL,
    `archive_id` VARCHAR(255) NOT NULL,
    `plan_id` VARCHAR(255) NOT NULL,
    `stage_index` BIGINT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    UNIQUE (`user_id`, `archive_id`),
    FOREIGN KEY (`user_id`, `plan_id`) REFERENCES {study_plans} (`user_id`, `plan_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,thread_id
CREATE TABLE IF NOT EXISTS {study_plan_sessions} (
    `user_id` VARCHAR(255) NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `plan_id` VARCHAR(255) NOT NULL DEFAULT '',
    `mode` LONGTEXT NOT NULL DEFAULT ('study'),
    `intake_active` BIGINT NOT NULL DEFAULT 0,
    `revision` BIGINT NOT NULL DEFAULT 0,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_user_id_thread_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`thread_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_user_id_thread_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: user_id,plan_id
CREATE TABLE IF NOT EXISTS {study_plans} (
    `user_id` VARCHAR(255) NOT NULL,
    `plan_id` VARCHAR(255) NOT NULL,
    `data` LONGTEXT NOT NULL,
    `revision` BIGINT NOT NULL,
    `updated_at` LONGTEXT NOT NULL,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    UNIQUE (`user_id`, `plan_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: reply_seq
CREATE TABLE IF NOT EXISTS {supervisor_turn_history} (
    `reply_seq` BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    `user_id` VARCHAR(255) NOT NULL,
    `project_id` LONGTEXT NOT NULL,
    `thread_id` LONGTEXT NOT NULL,
    `speaker_id` LONGTEXT NOT NULL,
    `message_id` LONGTEXT NOT NULL,
    `events` LONGTEXT NOT NULL,
    `compact` LONGTEXT,
    `uniq_user_id_project_id_thread_id_speaker_id_message_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`user_id`), HEX(`project_id`), HEX(`thread_id`), HEX(`speaker_id`), HEX(`message_id`)),256))) STORED INVISIBLE,
    INDEX `supervisor_recent_turns` (`user_id`, `project_id`(32), `thread_id`(32), `speaker_id`(32), `reply_seq`),
    UNIQUE (`uniq_user_id_project_id_thread_id_speaker_id_message_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;

-- Business key: scope,task_id
CREATE TABLE IF NOT EXISTS {task_threads} (
    `scope` LONGTEXT NOT NULL,
    `task_id` LONGTEXT NOT NULL,
    `revision` BIGINT,
    `updated` DOUBLE,
    `record` LONGTEXT,
    `rowid` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT INVISIBLE PRIMARY KEY,
    `uniq_scope_task_id` BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(CONCAT_WS(':', HEX(`scope`), HEX(`task_id`)),256))) STORED INVISIBLE,
    UNIQUE (`uniq_scope_task_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin;
