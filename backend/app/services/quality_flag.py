"""数据标记领域服务。

质检待办由复核转交单派生，同一条真实读数只保留一个待办。待办关联原始
复核清单（转交单）与读数快照，标记人从入场读数复核清单核对确切读数后
才能「添加标记」：

* 待办未被接手桥段的接手复核人确认前，任何桥段都无法添加标记；
* 旧桥段（读数已改归其它桥段）无权新增，只能由接手桥段负责人办理；
* 同一读数重复提交标记只更新理由，不产生第二条待办。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class QualityFlagService(BaseModuleService):
    MODULE = "quality_flag"
    ENTITY = "质量标记"
    OPERATION_TERM = "添加标记"
    ACTION_HOLD = None
    LIST_FIELDS = ["原始读数编号", "标记类型", "标记理由", "标记人", "登记编号", "负责人", "生效版本", "备注说明"]
    FILTER_FIELDS = ["原始读数id", "转交编号"]
    REQUIRED_FIELDS = ["原始读数编号", "标记类型", "标记理由"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"添加标记": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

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
            if field in ("原始读数id", "转交编号"):
                rows = [row for row in rows if str(row.get(field, "")) == expected_text]
            elif field == "原始读数编号":
                # 编号精确匹配，避免同前缀读数的标记互相串单。
                rows = [row for row in rows if str(row.get(field, "")).strip() == expected_text]
            elif field in self.LIST_FIELDS:
                rows = [
                    row for row in rows
                    if expected_text.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        rows.sort(key=lambda row: int(row.get("id", 0)))
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """直接登记入口保持兼容；由复核转交派生的待办走 review_handoff 服务。"""
        with store.edit(self.MODULE):
            return self._create_entry(values)

    def _run_action(
        self, entry_id: int, action: str, operator: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        operator = str(operator or "").strip()

        handoff_id = entry.get("转交编号")
        if action == "添加标记" and handoff_id is not None:
            handoff = store.find("review_handoff", int(handoff_id))
            if handoff is None:
                return None, "关联的复核转交单不存在，无法核验办理资格"
            if handoff.get("status") != "已接手":
                return None, (
                    f"接手复核人尚未确认接手（转交单状态：{handoff.get('status')}），"
                    "暂不能添加质量标记"
                )
            receiver = handoff.get("接手复核人", "")
            if not operator:
                return None, f"缺少操作人，该标记仅接手复核人 {receiver or '未安排'} 可办理"
            if operator != receiver:
                return None, (
                    f"读数已归桥段 {handoff.get('接手桥段')}，{operator} 无权新增标记，"
                    f"仅接手复核人 {receiver or '未安排'} 可办理"
                )
            entry["标记人"] = operator
            entry["关联复核清单"] = handoff.get("复核清单", "")
            entry["关联转交单"] = handoff_id

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "添加标记":
            handoff = store.find("review_handoff", int(handoff_id)) if handoff_id is not None else None
            if handoff is not None and handoff.get("status") == "已接手":
                handoff["status"] = "已办结"
                handoff["pending"] = False
        return entry, f"{self.ENTITY}已{action}"

    def run_action(
        self, entry_id: int, action: str, operator: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many([self.MODULE, "review_handoff"]):
            return self._run_action(entry_id, action, operator)
