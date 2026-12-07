from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(slots=True)
class BridgeConfig:
    telegram_bot_token: str
    telegram_chat_id: str
    mqtt_host: str
    mqtt_port: int
    telegram_egress_enabled: bool = True
    greenhouse1_base_url: str = ""
    greenhouse2_base_url: str = ""
    temperature_node_base_url: str = ""
    greenhouse_control_timeout_sec: float = 5.0
    telegram_poll_timeout_sec: int = 20
    telemetry_period_sec: int = 120
    post_command_snapshot_delay_sec: float = 2.0
    command_ttl_sec: int = 60
    loop_idle_sleep_sec: float = 0.25
    direct_control_host: str = "0.0.0.0"
    direct_control_port: int = 8787
    log_level: str = "INFO"
    pi_to_app_key_b64: str = ""
    app_to_pi_key_b64: str = ""
    command_polling_enabled: bool = True
    legacy_command_ingress_enabled: bool = True
    local_access_enabled: bool = False
    local_read_only: bool = True
    local_database_path: str = "local-data/greenhouse.sqlite3"
    local_access_network: str = "192.168.0.0/24"
    local_app_to_pi_key_b64: str = ""
    local_pi_to_app_key_b64: str = ""
    firebase_enabled: bool = False
    firebase_database_url: str = ""
    firebase_service_account_json: str = ""
    greenhouse_id: str = "g2"
    firebase_g1_state_path: str = "greenhouses/g1/state"
    firebase_g1_settings_path: str = "greenhouses/g1/settings"
    firebase_g1_history_path: str = "greenhouses/g1/history/samples"
    firebase_g1_commands_pending_path: str = "greenhouses/g1/commands/pending"
    firebase_g1_commands_history_path: str = "greenhouses/g1/commands/history"
    firebase_g2_state_path: str = "greenhouses/g2/state"
    firebase_g2_settings_path: str = "greenhouses/g2/settings"
    firebase_g2_commands_pending_path: str = "greenhouses/g2/commands/pending"
    firebase_g2_commands_history_path: str = "greenhouses/g2/commands/history"
    firebase_t3_state_path: str = "greenhouses/t3/state"
    firebase_processing_by: str = "raspberry_greenhouse_bridge"
    firebase_poll_interval_sec: float = 1.0
    firebase_command_expire_sec: int = 90
    firebase_stale_state_sec: int = 45
    greenhouse1_status_poll_interval_sec: float = 5.0
    firebase_g1_settings_refresh_sec: int = 60
    firebase_g1_settings_stale_sec: int = 180
    firebase_g2_settings_refresh_sec: int = 60
    firebase_g2_settings_stale_sec: int = 180
    g1_history_enabled: bool = False
    g1_history_interval_sec: int = 300
    g1_history_retention_days: int = 35
    g1_history_cleanup_interval_sec: int = 21600
    g1_history_source_stale_sec: int = 60
    g1_schedule_enabled: bool = False
    g1_schedule_temperature_enabled: bool = True
    g1_schedule_timezone: str = "Europe/Kyiv"
    g1_schedule_morning_hour: int = 6
    g1_schedule_morning_temp: float = 17.0
    g1_schedule_afternoon_hour: int = 15
    g1_schedule_afternoon_temp: float = 20.0
    g1_schedule_tighten_sec: float = 150.0
    g1_schedule_poll_sec: int = 30
    g1_schedule_state_file: str = "g1_schedule_state.json"
    dry_run: bool = False

    @classmethod
    def from_env(cls, prefix: str = "GREENHOUSE_BRIDGE_") -> "BridgeConfig":
        return cls(
            telegram_bot_token=cls._require(prefix, "TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=cls._require(prefix, "TELEGRAM_CHAT_ID"),
            telegram_egress_enabled=cls._bool_env(
                os.getenv(f"{prefix}TELEGRAM_EGRESS_ENABLED", "1")
            ),
            mqtt_host=cls._require(prefix, "MQTT_HOST"),
            mqtt_port=int(cls._require(prefix, "MQTT_PORT")),
            greenhouse1_base_url=os.getenv(f"{prefix}GREENHOUSE1_BASE_URL", "").strip(),
            greenhouse2_base_url=os.getenv(f"{prefix}GREENHOUSE2_BASE_URL", "").strip(),
            temperature_node_base_url=os.getenv(
                f"{prefix}TEMPERATURE_NODE_BASE_URL", ""
            ).strip(),
            greenhouse_control_timeout_sec=float(
                os.getenv(f"{prefix}GREENHOUSE_CONTROL_TIMEOUT_SEC", "5.0")
            ),
            telegram_poll_timeout_sec=int(os.getenv(f"{prefix}TELEGRAM_POLL_TIMEOUT_SEC", "20")),
            telemetry_period_sec=int(os.getenv(f"{prefix}TELEMETRY_PERIOD_SEC", "120")),
            post_command_snapshot_delay_sec=float(
                os.getenv(f"{prefix}POST_COMMAND_SNAPSHOT_DELAY_SEC", "2.0")
            ),
            command_ttl_sec=int(os.getenv(f"{prefix}COMMAND_TTL_SEC", "60")),
            loop_idle_sleep_sec=float(os.getenv(f"{prefix}LOOP_IDLE_SLEEP_SEC", "0.25")),
            direct_control_host=(
                os.getenv(f"{prefix}DIRECT_CONTROL_HOST", "0.0.0.0").strip() or "0.0.0.0"
            ),
            direct_control_port=int(os.getenv(f"{prefix}DIRECT_CONTROL_PORT", "8787")),
            log_level=os.getenv(f"{prefix}LOG_LEVEL", "INFO").strip() or "INFO",
            pi_to_app_key_b64=cls._require(prefix, "PI_TO_APP_KEY_B64"),
            app_to_pi_key_b64=cls._require(prefix, "APP_TO_PI_KEY_B64"),
            command_polling_enabled=cls._bool_env(
                os.getenv(f"{prefix}COMMAND_POLLING_ENABLED", "1")
            ),
            legacy_command_ingress_enabled=cls._bool_env(
                os.getenv(
                    f"{prefix}LEGACY_COMMAND_INGRESS_ENABLED",
                    "0" if cls._bool_env(os.getenv(f"{prefix}FIREBASE_ENABLED", "0")) else "1",
                )
            ),
            local_access_enabled=cls._bool_env(os.getenv(f"{prefix}LOCAL_ACCESS_ENABLED", "0")),
            local_read_only=cls._bool_env(os.getenv(f"{prefix}LOCAL_READ_ONLY", "1")),
            local_database_path=os.getenv(f"{prefix}LOCAL_DATABASE_PATH", "local-data/greenhouse.sqlite3"),
            local_access_network=os.getenv(f"{prefix}LOCAL_ACCESS_NETWORK", "192.168.0.0/24"),
            local_app_to_pi_key_b64=os.getenv(f"{prefix}LOCAL_APP_TO_PI_KEY_B64", ""),
            local_pi_to_app_key_b64=os.getenv(f"{prefix}LOCAL_PI_TO_APP_KEY_B64", ""),
            firebase_enabled=cls._bool_env(
                os.getenv(f"{prefix}FIREBASE_ENABLED", "0")
            ),
            firebase_database_url=os.getenv(f"{prefix}FIREBASE_DATABASE_URL", "").strip(),
            firebase_service_account_json=os.getenv(
                f"{prefix}FIREBASE_SERVICE_ACCOUNT_JSON", ""
            ).strip(),
            greenhouse_id=os.getenv(f"{prefix}GREENHOUSE_ID", "g2").strip() or "g2",
            firebase_g1_state_path=(
                os.getenv(f"{prefix}FIREBASE_G1_STATE_PATH", "greenhouses/g1/state").strip()
                or "greenhouses/g1/state"
            ),
            firebase_g1_settings_path=(
                os.getenv(
                    f"{prefix}FIREBASE_G1_SETTINGS_PATH",
                    "greenhouses/g1/settings",
                ).strip()
                or "greenhouses/g1/settings"
            ),
            firebase_g1_history_path=(
                os.getenv(
                    f"{prefix}FIREBASE_G1_HISTORY_PATH",
                    "greenhouses/g1/history/samples",
                ).strip()
                or "greenhouses/g1/history/samples"
            ),
            firebase_g1_commands_pending_path=(
                os.getenv(
                    f"{prefix}FIREBASE_G1_COMMANDS_PENDING_PATH",
                    "greenhouses/g1/commands/pending",
                ).strip()
                or "greenhouses/g1/commands/pending"
            ),
            firebase_g1_commands_history_path=(
                os.getenv(
                    f"{prefix}FIREBASE_G1_COMMANDS_HISTORY_PATH",
                    "greenhouses/g1/commands/history",
                ).strip()
                or "greenhouses/g1/commands/history"
            ),
            firebase_g2_state_path=(
                os.getenv(f"{prefix}FIREBASE_G2_STATE_PATH", "greenhouses/g2/state").strip()
                or "greenhouses/g2/state"
            ),
            firebase_g2_settings_path=(
                os.getenv(
                    f"{prefix}FIREBASE_G2_SETTINGS_PATH",
                    "greenhouses/g2/settings",
                ).strip()
                or "greenhouses/g2/settings"
            ),
            firebase_g2_commands_pending_path=(
                os.getenv(
                    f"{prefix}FIREBASE_G2_COMMANDS_PENDING_PATH",
                    "greenhouses/g2/commands/pending",
                ).strip()
                or "greenhouses/g2/commands/pending"
            ),
            firebase_g2_commands_history_path=(
                os.getenv(
                    f"{prefix}FIREBASE_G2_COMMANDS_HISTORY_PATH",
                    "greenhouses/g2/commands/history",
                ).strip()
                or "greenhouses/g2/commands/history"
            ),
            firebase_t3_state_path=(
                os.getenv(f"{prefix}FIREBASE_T3_STATE_PATH", "greenhouses/t3/state").strip()
                or "greenhouses/t3/state"
            ),
            firebase_processing_by=(
                os.getenv(
                    f"{prefix}FIREBASE_PROCESSING_BY",
                    "raspberry_greenhouse_bridge",
                ).strip()
                or "raspberry_greenhouse_bridge"
            ),
            firebase_poll_interval_sec=float(
                os.getenv(f"{prefix}POLL_INTERVAL_SEC", "1.0")
            ),
            firebase_command_expire_sec=int(
                os.getenv(f"{prefix}COMMAND_EXPIRE_SEC", "90")
            ),
            firebase_stale_state_sec=int(
                os.getenv(f"{prefix}STALE_STATE_SEC", "45")
            ),
            greenhouse1_status_poll_interval_sec=float(
                os.getenv(f"{prefix}GREENHOUSE1_STATUS_POLL_INTERVAL_SEC", "5.0")
            ),
            firebase_g1_settings_refresh_sec=max(
                15, int(os.getenv(f"{prefix}G1_SETTINGS_REFRESH_SEC", "60"))
            ),
            firebase_g1_settings_stale_sec=max(
                60, int(os.getenv(f"{prefix}G1_SETTINGS_STALE_SEC", "180"))
            ),
            firebase_g2_settings_refresh_sec=max(
                15, int(os.getenv(f"{prefix}G2_SETTINGS_REFRESH_SEC", "60"))
            ),
            firebase_g2_settings_stale_sec=max(
                60, int(os.getenv(f"{prefix}G2_SETTINGS_STALE_SEC", "180"))
            ),
            g1_history_enabled=cls._bool_env(
                os.getenv(f"{prefix}G1_HISTORY_ENABLED", "0")
            ),
            g1_history_interval_sec=max(
                60, int(os.getenv(f"{prefix}G1_HISTORY_INTERVAL_SEC", "300"))
            ),
            g1_history_retention_days=max(
                1, int(os.getenv(f"{prefix}G1_HISTORY_RETENTION_DAYS", "35"))
            ),
            g1_history_cleanup_interval_sec=max(
                300,
                int(os.getenv(f"{prefix}G1_HISTORY_CLEANUP_INTERVAL_SEC", "21600")),
            ),
            g1_history_source_stale_sec=max(
                15, int(os.getenv(f"{prefix}G1_HISTORY_SOURCE_STALE_SEC", "60"))
            ),
            g1_schedule_enabled=cls._bool_env(
                os.getenv(f"{prefix}G1_SCHEDULE_ENABLED", "0")
            ),
            g1_schedule_temperature_enabled=cls._bool_env(
                os.getenv(f"{prefix}G1_SCHEDULE_TEMPERATURE_ENABLED", "1")
            ),
            g1_schedule_timezone=(
                os.getenv(f"{prefix}G1_SCHEDULE_TIMEZONE", "Europe/Kyiv").strip()
                or "Europe/Kyiv"
            ),
            g1_schedule_morning_hour=int(
                os.getenv(f"{prefix}G1_SCHEDULE_MORNING_HOUR", "6")
            ),
            g1_schedule_morning_temp=float(
                os.getenv(f"{prefix}G1_SCHEDULE_MORNING_TEMP", "17")
            ),
            g1_schedule_afternoon_hour=int(
                os.getenv(f"{prefix}G1_SCHEDULE_AFTERNOON_HOUR", "15")
            ),
            g1_schedule_afternoon_temp=float(
                os.getenv(f"{prefix}G1_SCHEDULE_AFTERNOON_TEMP", "20")
            ),
            g1_schedule_tighten_sec=float(
                os.getenv(f"{prefix}G1_SCHEDULE_TIGHTEN_SEC", "150")
            ),
            g1_schedule_poll_sec=max(
                15, int(os.getenv(f"{prefix}G1_SCHEDULE_POLL_SEC", "30"))
            ),
            g1_schedule_state_file=(
                os.getenv(
                    f"{prefix}G1_SCHEDULE_STATE_FILE",
                    "g1_schedule_state.json",
                ).strip()
                or "g1_schedule_state.json"
            ),
            dry_run=cls._bool_env(os.getenv(f"{prefix}DRY_RUN", "0")),
        )

    @staticmethod
    def _require(prefix: str, suffix: str) -> str:
        env_name = f"{prefix}{suffix}"
        value = os.getenv(env_name, "").strip()
        if not value:
            raise RuntimeError(f"Missing required environment variable: {env_name}")
        return value

    @staticmethod
    def _bool_env(raw: str) -> bool:
        return raw.strip().lower() not in {"0", "false", "no", "off"}
