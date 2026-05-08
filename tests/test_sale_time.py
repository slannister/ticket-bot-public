from click.testing import CliRunner

from ticket_bot.cli import cli
from ticket_bot.telegram_bot import TelegramBotRunner
from ticket_bot.utils.sale_time import parse_sale_time


def test_parse_sale_time_accepts_chinese_datetime_with_weekday():
    assert parse_sale_time("2026年3月7日(六) 12:00") == "2026-03-07T12:00:00+08:00"


def test_parse_sale_time_accepts_existing_slash_format():
    assert parse_sale_time("2026/03/07 12:00") == "2026-03-07T12:00:00+08:00"


def test_parse_sale_time_keeps_valid_iso_8601():
    assert parse_sale_time("2026-03-07T12:00:00+08:00") == "2026-03-07T12:00:00+08:00"


def test_telegram_sale_time_parser_uses_shared_parser():
    assert TelegramBotRunner._parse_sale_time("2026年3月7日(六) 12:00") == "2026-03-07T12:00:00+08:00"


def test_iso_time_command_outputs_sale_time_value():
    result = CliRunner().invoke(cli, ["iso-time", "2026年3月7日(六) 12:00"])

    assert result.exit_code == 0, result.output
    assert result.output.strip() == "2026-03-07T12:00:00+08:00"


def test_iso_time_command_rejects_invalid_datetime():
    result = CliRunner().invoke(cli, ["iso-time", "not a time"])

    assert result.exit_code != 0
    assert "無法解析時間" in result.output
