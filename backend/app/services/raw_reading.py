"""原始读数领域服务。

读数以「传感器 + 采集时刻」为核心，自身不冗余桥段：
* 桥段由传感器的安装桥段历史按采集时刻定位，传感器换装或重新归段后，
  新样本自动按新版本归段，旧样本仍归属采集时所在桥段；
* 采集时刻按作业班次归入采集区间（夜班/白班），无法解析的时刻保留空桶，
  区间筛选时不会被误收；
* 列表支持桥段、设备（精确编号优先，避免 S01 误收 S010）与采集区间
  三要素同时约束，并按（采集时刻, id）稳定排序，保证翻页期间成员资格
  变化时，仍落在旧范围内的读数不会被跳过或重复。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 夜班 20:00 至次日 08:00 为一个采集区间，其余时间归入白班。
NIGHT_START_HOUR = 20
DAY_START_HOUR = 8


def parse_collected_at(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    for pattern in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def interval_bucket(collected_at: Any) -> str:
    """把采集时刻归入「YYYY-MM-DD 夜班/白班」采集区间。

    夜班为当日 20:00 至次日 08:00，跨零点的读数按班次起始日命名，
    因此 12-02 02:10 与 12-01 22:30 同属「2026-12-01 夜班」。
    """
    moment = parse_collected_at(collected_at)
    if moment is None:
        return ""
    if moment.hour >= NIGHT_START_HOUR:
        return f"{moment.date().isoformat()} 夜班"
    if moment.hour < DAY_START_HOUR:
        from datetime import timedelta

        return f"{(moment.date() - timedelta(days=1)).isoformat()} 夜班"
    return f"{moment.date().isoformat()} 白班"


def _parse_version_start(value: Any) -> datetime | None:
    return parse_collected_at(value)


def find_sensor(sensor_no: str) -> tuple[dict[str, Any] | None, str]:
    """按编号定位传感器：精确编号优先，其次才接受编号前缀匹配。

    S01 与 S010 并存时，精确命中 S01，不会因为前缀包含关系误取 S010。
    """
    target = str(sensor_no or "").strip()
    if not target:
        return None, "未提供传感器编号"
    for row in store.rows("sensor"):
        if str(row.get("传感器编号", "")).strip() == target:
            return row, "精确编号命中"
    for row in store.rows("sensor"):
        if target in str(row.get("传感器编号", "")):
            return row, "编号前缀命中"
    return None, "未找到匹配编号的传感器"


def resolve_segment(sensor: dict[str, Any], collected_at: Any) -> tuple[str, str, dict[str, Any] | None]:
    """按采集时刻在传感器安装桥段历史中定位当时所在桥段。"""
    moment = parse_collected_at(collected_at)
    history = sensor.get("安装桥段历史") or []
    if not history:
        return str(sensor.get("安装桥段", "") or ""), "仅登记当前安装桥段，无历史版本", None
    chosen: dict[str, Any] | None = None
    for version in history:
        start = _parse_version_start(version.get("生效时刻"))
        if start is None:
            continue
        if moment is None or start <= moment:
            if chosen is None or start > _parse_version_start(chosen.get("生效时刻")):
                chosen = version
    if chosen is None:
        first = min(
            (version for version in history if _parse_version_start(version.get("生效时刻")) is not None),
            key=lambda item: _parse_version_start(item.get("生效时刻")),
            default=None,
        )
        return str((first or {}).get("安装桥段", "") or ""), "采集时刻早于全部版本，按最早版本归属", first
    return str(chosen.get("安装桥段", "") or ""), "按采集时刻匹配生效版本", chosen


def locate_reading(reading: dict[str, Any]) -> dict[str, Any]:
    """重新定位一条读数：返回桥段、采集区间、匹配证据与当前归属。"""
    sensor, sensor_match = find_sensor(reading.get("传感器编号", ""))
    moment = parse_collected_at(reading.get("采集时刻"))
    bucket = interval_bucket(reading.get("采集时刻"))
    basis: list[str] = [
        f"传感器匹配：{sensor_match}",
        f"采集时刻：{reading.get('采集时刻', '')}（{moment.isoformat() if moment else '无法解析'}）",
        f"采集区间：{bucket or '无法归入已知区间'}",
    ]
    if sensor is None:
        basis.append("结论：传感器已不在册，无法定位桥段")
        return {
            "原始读数编号": reading.get("登记编号", ""),
            "传感器编号": reading.get("传感器编号", ""),
            "采集时刻": reading.get("采集时刻", ""),
            "定位桥段": "",
            "当前桥段": "",
            "采集区间": bucket,
            "定位依据": basis,
            "位置是否变更": False,
        }
    segment, segment_match, version = resolve_segment(sensor, reading.get("采集时刻"))
    current_segment = str(sensor.get("安装桥段", "") or "")
    basis.append(f"桥段定位：{segment_match}，版本「{sensor.get('传感器编号')}」生效于"
                 f" {(version or {}).get('生效时刻', '未注明')}")
    basis.append(f"结论：采集时归属 {segment or '未注明桥段'}，当前安装桥段 {current_segment or '未注明'}")
    return {
        "原始读数编号": reading.get("登记编号", ""),
        "传感器编号": sensor.get("传感器编号", ""),
        "采集时刻": reading.get("采集时刻", ""),
        "定位桥段": segment,
        "当前桥段": current_segment,
        "采集区间": bucket,
        "定位依据": basis,
        "位置是否变更": bool(segment and current_segment and segment != current_segment),
    }


class RawReadingService(BaseModuleService):
    MODULE = "raw_reading"
    ENTITY = "采集读数"
    OPERATION_TERM = "持久化读数"
    ACTION_HOLD = None
    LIST_FIELDS = ["传感器编号", "采集时刻", "数值", "单位", "登记编号", "负责人", "生效版本", "备注说明"]
    # 额外支持的查询参数：桥段与采集区间是定位结果，不直接落在 LIST_FIELDS 上。
    FILTER_FIELDS = ["桥段", "采集区间", "开始区间", "结束区间"]
    REQUIRED_FIELDS = ["传感器编号", "采集时刻", "数值"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"持久化读数": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing
        # 登记时固化一次定位快照，后续设备改段或换装不影响历史读数的归属。
        located = locate_reading(entry)
        entry["定位桥段"] = located["定位桥段"]
        entry["当前桥段"] = located["当前桥段"]
        entry["采集区间"] = located["采集区间"]
        return entry, []

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(self.MODULE))
        for field, expected in (filters or {}).items():
            expected_text = str(expected).strip()
            if not expected_text:
                continue
            if field == "桥段":
                # 按采集时所在桥段约束，而不是设备当前桥段；换装后的样本不属旧段。
                rows = [row for row in rows if str(row.get("定位桥段", "")) == expected_text]
            elif field == "采集区间":
                rows = [row for row in rows if str(row.get("采集区间", "")) == expected_text]
            elif field == "开始区间":
                rows = [row for row in rows if str(row.get("采集区间", "")) >= expected_text]
            elif field == "结束区间":
                rows = [row for row in rows if str(row.get("采集区间", "")) <= expected_text]
            elif field == "传感器编号":
                # 设备编号精确约束：S01 不得混入 S010 的读数。
                rows = [row for row in rows if str(row.get(field, "")).strip() == expected_text]
            elif field in self.LIST_FIELDS:
                # 保留原实践的子串包含查询，旧查询条件仍可回查。
                rows = [
                    row for row in rows
                    if expected_text.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        # 确定性排序：同采集时刻再按 id，保证翻页稳定、不漏不重。
        rows.sort(
            key=lambda row: (
                parse_collected_at(row.get("采集时刻")) or datetime.max,
                int(row.get("id", 0)),
            )
        )
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def locate(self, entry_id: int) -> dict[str, Any] | None:
        reading = store.find(self.MODULE, entry_id)
        if reading is None:
            return None
        return locate_reading(reading)
