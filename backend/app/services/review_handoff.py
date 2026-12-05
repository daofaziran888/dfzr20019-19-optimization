"""入场读数复核转交服务。

夜间检修人员在旧页筛出换装前的一批读数后，可把其中一笔准确转交给质量标记
办理。转交时按「桥段 + 设备 + 采集时刻」重新定位：

* 同一条真实读数重复转交只生成一个质检待办，转交单也保持唯一；
* 读数已被管理员改归其它桥段时，重新定位的依据随转交结果退回原经办人，
  接手桥段与接手复核人按新位置确定，原经办人可据新位置重新提交；
* 旧桥段无权新增质量标记，只能拿到接手桥段可继续办理的转交结果；
* 接手复核人确认接手后，才允许在质量标记模块执行「添加标记」。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.raw_reading import locate_reading
from app.store import store


class ReviewHandoffService(BaseModuleService):
    MODULE = "review_handoff"
    ENTITY = "复核转交"
    OPERATION_TERM = "转交复核"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "原始读数编号", "传感器编号", "采集时刻", "原桥段", "接手桥段",
        "原经办人", "接手复核人", "转交时刻", "复核清单", "定位依据", "备注说明",
    ]
    FILTER_FIELDS = ["接手桥段", "原桥段", "接手复核人", "原经办人"]
    REQUIRED_FIELDS = ["原始读数编号", "原经办人"]
    STATUS_ORDER = ["待接手", "已接手", "已退回", "已办结"]
    ACTION_RULES = {"确认接手": "已接手", "退回转交": "已退回", "办结转交": "已办结"}
    NEGATIVE_ACTIONS = ["退回转交"]

    def _segment_owner(self, segment: str) -> str:
        for row in store.rows("bridge_seg"):
            if str(row.get("段号", "")).strip() == str(segment or "").strip():
                return str(row.get("负责人", "") or "")
        return ""

    def handoff(
        self,
        reading_id: int,
        operator: str,
        note: str | None = None,
        origin_segment: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        operator = str(operator or "").strip()
        if not operator:
            return None, "缺少转交经办人"
        origin_segment = str(origin_segment or "").strip()
        with store.edit_many(["raw_reading", "quality_flag", "review_handoff"]):
            reading = store.find("raw_reading", reading_id)
            if reading is None:
                return None, f"采集读数 {reading_id} 不存在或已归档"
            located = locate_reading(reading)
            receiver_segment = located["定位桥段"]
            receiver = self._segment_owner(receiver_segment)
            # 经办人来自旧页：其页面临场桥段与重新定位结果不一致，即发生了改归。
            relocated = bool(
                origin_segment
                and receiver_segment
                and origin_segment != receiver_segment
            )
            if relocated:
                located["定位依据"].insert(
                    0,
                    f"原经办人按旧页桥段 {origin_segment} 发起，重新定位结果为 "
                    f"{receiver_segment}，本依据退回原经办人核对",
                )
            handoff_rows = store.rows("review_handoff")
            flag_rows = store.rows("quality_flag")

            existing = next(
                (row for row in handoff_rows if int(row.get("原始读数id", -1)) == reading_id),
                None,
            )
            if existing is not None:
                # 重新提交或重复转交：刷新定位依据与接手信息，但绝不重复建待办。
                existing["接手桥段"] = receiver_segment
                existing["接手复核人"] = receiver
                existing["定位依据"] = located["定位依据"]
                existing["位置是否变更"] = relocated
                if note:
                    existing["备注说明"] = note
                todo = next(
                    (row for row in flag_rows
                     if int(row.get("原始读数id", -2)) == reading_id),
                    None,
                )
                return existing, self._handoff_message(existing, todo, duplicated=True)

            todo = next(
                (row for row in flag_rows
                 if int(row.get("原始读数id", -2)) == reading_id),
                None,
            )
            if todo is None:
                todo = {
                    "id": max((int(row.get("id", 0)) for row in flag_rows), default=0) + 1,
                    "status": "待确认",
                    "pending": True,
                    "abnormal": False,
                    "原始读数id": reading_id,
                    "原始读数编号": reading.get("登记编号", ""),
                    "标记类型": "待复核",
                    "标记理由": "入场读数复核清单转交办，待接手人核对确切读数",
                    "标记人": "",
                    "登记编号": f"REV-{reading_id:04d}",
                    "负责人": receiver,
                    "生效版本": "",
                    "备注说明": f"由 {operator} 从 {origin_segment or located['定位桥段'] or '未知桥段'} 复核清单转交",
                    "读数快照": {
                        "登记编号": reading.get("登记编号", ""),
                        "传感器编号": reading.get("传感器编号", ""),
                        "采集时刻": reading.get("采集时刻", ""),
                        "数值": reading.get("数值", ""),
                        "单位": reading.get("单位", ""),
                        "定位桥段": located["定位桥段"],
                        "采集区间": located["采集区间"],
                    },
                    "转交编号": None,
                }
                flag_rows.append(todo)

            entry = {
                "id": max((int(row.get("id", 0)) for row in handoff_rows), default=0) + 1,
                "status": "待接手",
                "pending": True,
                "abnormal": False,
                "原始读数id": reading_id,
                "原始读数编号": reading.get("登记编号", ""),
                "传感器编号": reading.get("传感器编号", ""),
                "采集时刻": reading.get("采集时刻", ""),
                "原桥段": origin_segment or receiver_segment,
                "接手桥段": receiver_segment,
                "原经办人": operator,
                "接手复核人": receiver,
                "转交时刻": reading.get("采集时刻", ""),
                "复核清单": reading.get("登记编号", ""),
                "定位依据": located["定位依据"],
                "位置是否变更": relocated,
                "质检待办id": todo["id"],
                "备注说明": note or "",
            }
            todo["转交编号"] = entry["id"]
            handoff_rows.append(entry)
            return entry, self._handoff_message(entry, todo, duplicated=False)

    def _handoff_message(
        self, entry: dict[str, Any], todo: dict[str, Any] | None, *, duplicated: bool
    ) -> str:
        prefix = "该读数已存在转交记录，已复用原质检待办" if duplicated else "复核转交已受理"
        if entry.get("位置是否变更"):
            return (
                f"{prefix}：读数已改归桥段 {entry['接手桥段']}，"
                f"接手复核人 {entry['接手复核人'] or '未安排'}，"
                "重新定位依据已退回原经办人，请按新位置与负责人重新提交或等待接手"
            )
        return (
            f"{prefix}：接手桥段 {entry['接手桥段'] or '未定位'}，"
            f"接手复核人 {entry['接手复核人'] or '未安排'}，质检待办 {todo['id'] if todo else '未生成'}"
        )

    def _run_action(self, entry_id: int, action: str, operator: str | None = None):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        operator = str(operator or "").strip()
        if action in ("确认接手", "办结转交"):
            if not operator:
                return None, "缺少操作人，无法核验接手资格"
            if operator != entry.get("接手复核人"):
                return None, (
                    f"仅接手复核人 {entry.get('接手复核人') or '未安排'} 可执行「{action}」，"
                    f"{operator} 无权办理"
                )
        if action == "确认接手" and entry.get("status") != "待接手":
            return None, f"转交单当前状态为 {entry.get('status')}，无需重复接手"
        entry["status"] = target
        entry["pending"] = target == "待接手"
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        # 接手确认后同步开放对应质检待办的办理资格。
        if action == "确认接手":
            todo = store.find("quality_flag", int(entry.get("质检待办id", -1)))
            if todo is not None:
                todo["负责人"] = operator
                todo["备注说明"] = (
                    f"{todo.get('备注说明', '')}；接手复核人 {operator} 已确认，可添加标记"
                ).strip("；")
        return entry, f"{self.ENTITY}已{action}"

    def run_action(
        self, entry_id: int, action: str, operator: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many([self.MODULE, "quality_flag"]):
            return self._run_action(entry_id, action, operator)
