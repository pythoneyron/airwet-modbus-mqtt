import sys

from airwet.config import ConfigError, load_config


def main() -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1

    sensor_count = sum(len(zone.sensor_addresses) for zone in config.zones)
    print(
        f"Airwet configuration loaded (mode={config.mode}, zones={len(config.zones)}, "
        f"sensors={sensor_count}, poll_interval={config.poll_interval_seconds:g}s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
