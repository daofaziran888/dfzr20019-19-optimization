"""入场读数复核：三要素定位、稳定分页、转交幂等与接手权限的契约测试。"""

import importlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class ReviewWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.dict(os.environ, {"WORKBENCH_DB": str(Path(temp) / "workbench.sqlite3")})
        )
        # 服务在导入时即绑定全局 store，按依赖顺序 reload 以指向隔离数据库。
        import app.store
        import app.services.base
        import app.services.raw_reading
        import app.services.quality_flag
        import app.services.review_handoff
        import app.services
        importlib.reload(app.store)
        importlib.reload(app.services.base)
        importlib.reload(app.services.raw_reading)
        importlib.reload(app.services.quality_flag)
        importlib.reload(app.services.review_handoff)
        importlib.reload(app.services)
        from app.services import service_for
        from app.store import store
        self.service_for = service_for
        self.store = store
        self.readings = service_for("raw_reading")
        self.handoffs = service_for("review_handoff")
        self.flags = service_for("quality_flag")

    def codes(self, items):
        return [item["登记编号"] for item in items]

    # --- 查询定位 -------------------------------------------------------

    def test_three_filters_conjunct_without_prefix_leak(self):
        items, total = self.readings.list_entries(
            filters={"桥段": "B1", "传感器编号": "S01", "采集区间": "2026-12-01 夜班"}
        )
        self.assertEqual(self.codes(items), ["R15", "R16", "R17"])
        self.assertEqual(total, 3)
        for item in items:
            self.assertEqual(item["传感器编号"], "S01")
            self.assertEqual(item["定位桥段"], "B1")

        s01, _ = self.readings.list_entries(filters={"传感器编号": "S01"})
        s010, _ = self.readings.list_entries(filters={"传感器编号": "S010"})
        self.assertEqual(self.codes(s01), ["R15", "R16", "R17", "R18", "R19"])
        self.assertEqual(self.codes(s010), ["R20", "R21"])

    def test_reinstalled_readings_stay_in_old_segment(self):
        # S01 当前在 B2，但其换装前读数仍按历史版本归属 B1。
        b1, _ = self.readings.list_entries(filters={"桥段": "B1"})
        b2, _ = self.readings.list_entries(filters={"桥段": "B2"})
        self.assertIn("R19", self.codes(b1))
        self.assertNotIn("R20", self.codes(b2))
        self.assertEqual(self.codes(b2), [])

    def test_legacy_substring_filter_still_works(self):
        items, total = self.readings.list_entries(filters={"负责人": "周"})
        self.assertEqual(total, 8)
        self.assertTrue(all("周" in item["负责人"] for item in items))

    def test_interval_range_and_night_bucket_boundaries(self):
        # 跨零点的凌晨读数归入前一日夜班，与当晚 20 点后的读数同桶。
        located = self.readings.locate(5)  # R16 = 2026-12-02 02:10
        self.assertEqual(located["采集区间"], "2026-12-01 夜班")
        # 闭区间范围筛选：桥段、设备与区间同时约束。
        items, total = self.readings.list_entries(
            filters={
                "桥段": "B1",
                "传感器编号": "S01",
                "开始区间": "2026-12-01 夜班",
                "结束区间": "2026-12-02 夜班",
            }
        )
        self.assertEqual(self.codes(items), ["R15", "R16", "R17", "R19"])
        self.assertEqual(total, 4)
        # 换装后的白班样本不在夜班范围内。
        items, _ = self.readings.list_entries(
            filters={"采集区间": "2026-12-02 白班", "传感器编号": "S01"}
        )
        self.assertEqual(self.codes(items), ["R18"])
        # 无法解析时刻的记录不会被区间筛选误收。
        items, _ = self.readings.list_entries(filters={"开始区间": "2026-01-01 夜班"})
        self.assertTrue(all(item["采集区间"] for item in items))

    def test_pagination_stable_when_segmentation_changes(self):
        filters = {"桥段": "B1", "采集区间": "2026-12-01 夜班"}
        page1, total = self.readings.list_entries(filters=filters, page=1, size=2)
        page2, _ = self.readings.list_entries(filters=filters, page=2, size=2)
        page3, _ = self.readings.list_entries(filters=filters, page=3, size=2)
        before = self.codes(page1) + self.codes(page2) + self.codes(page3)
        self.assertEqual(total, 5)
        self.assertEqual(len(before), len(set(before)))

        # 翻页期间管理员重新归段：把 R16 改归 B2，其余仍在旧范围的读数
        # 必须保持稳定、不重不漏（直接模拟管理员对该读数的更正结果）。
        with self.store.edit("raw_reading"):
            r16 = next(row for row in self.store.rows("raw_reading")
                       if row["登记编号"] == "R16")
            r16["定位桥段"] = "B2"

        again1, new_total = self.readings.list_entries(filters=filters, page=1, size=2)
        again2, _ = self.readings.list_entries(filters=filters, page=2, size=2)
        again3, _ = self.readings.list_entries(filters=filters, page=3, size=2)
        after = self.codes(again1) + self.codes(again2) + self.codes(again3)
        self.assertEqual(new_total, 4)
        self.assertEqual(len(after), len(set(after)))
        self.assertNotIn("R16", after)
        # 仍在旧范围的其它读数一条不少。
        self.assertEqual(set(after), set(before) - {"R16"})
        # 排序键未变的记录顺序保持稳定。
        self.assertEqual(again1[0]["登记编号"], "R15")

    def test_locate_returns_reposition_basis(self):
        located = self.readings.locate(8)
        self.assertEqual(located["原始读数编号"], "R19")
        self.assertEqual(located["定位桥段"], "B1")
        self.assertEqual(located["当前桥段"], "B2")
        self.assertEqual(located["采集区间"], "2026-12-02 夜班")
        self.assertTrue(located["位置是否变更"])
        self.assertTrue(any("精确编号命中" in line for line in located["定位依据"]))

    # --- 转交与权限 -----------------------------------------------------

    def _reassign_r19_to_b2(self):
        """模拟管理员在检修员转交前，把 R19 更正归 B2 并安排吴乙接手。"""
        with self.store.edit("sensor"):
            s01 = next(row for row in self.store.rows("sensor") if row["传感器编号"] == "S01")
            s01["安装桥段历史"].insert(
                0, {"安装桥段": "B2", "生效时刻": "2026-12-03 00:00"}
            )

    def test_handoff_repositioned_reading_routes_to_new_segment(self):
        self._reassign_r19_to_b2()
        located = self.readings.locate(8)
        self.assertEqual(located["定位桥段"], "B2")

        entry, message = self.handoffs.handoff(
            8, "检修员-赵丙", origin_segment="B1"
        )
        self.assertEqual(entry["原桥段"], "B1")
        self.assertEqual(entry["接手桥段"], "B2")
        self.assertEqual(entry["接手复核人"], "吴乙")
        self.assertTrue(entry["位置是否变更"])
        self.assertIn("重新定位结果为 B2", entry["定位依据"][0])
        self.assertIn("退回原经办人", message)
        # 标记回执关联原复核清单。
        todo = self.store.find("quality_flag", entry["质检待办id"])
        self.assertEqual(todo["转交编号"], entry["id"])
        self.assertEqual(todo["读数快照"]["登记编号"], "R19")
        self.assertEqual(todo["读数快照"]["数值"], "1.30")

    def test_repeat_handoff_creates_single_todo(self):
        self._reassign_r19_to_b2()
        first, _ = self.handoffs.handoff(8, "检修员-赵丙", origin_segment="B1")
        second, _ = self.handoffs.handoff(8, "检修员-赵丙", origin_segment="B1")
        self.assertEqual(first["id"], second["id"])
        todos = [
            row for row in self.store.rows("quality_flag")
            if row.get("原始读数id") == 8
        ]
        self.assertEqual(len(todos), 1)
        handoffs = [
            row for row in self.store.rows("review_handoff")
            if row.get("原始读数id") == 8
        ]
        self.assertEqual(len(handoffs), 1)

    def test_old_segment_cannot_flag_until_receiver_accepts(self):
        self._reassign_r19_to_b2()
        entry, _ = self.handoffs.handoff(8, "检修员-赵丙", origin_segment="B1")
        todo_id = entry["质检待办id"]

        # B1 负责人无权新增标记。
        blocked, message = self.flags.run_action(todo_id, "添加标记", "周甲")
        self.assertIsNone(blocked)
        self.assertIn("暂不能添加质量标记", message)

        # 接手前 B2 负责人同样不能直接标记。
        blocked, _ = self.flags.run_action(todo_id, "添加标记", "吴乙")
        self.assertIsNone(blocked)

        # 非接手人不能确认接手。
        rejected, message = self.handoffs.run_action(entry["id"], "确认接手", "周甲")
        self.assertIsNone(rejected)
        self.assertIn("无权办理", message)

        # B2 接手人确认后才可添加标记，B1 仍被拒绝。
        accepted, _ = self.handoffs.run_action(entry["id"], "确认接手", "吴乙")
        self.assertEqual(accepted["status"], "已接手")
        blocked, message = self.flags.run_action(todo_id, "添加标记", "周甲")
        self.assertIsNone(blocked)
        self.assertIn("无权新增标记", message)

        flagged, _ = self.flags.run_action(todo_id, "添加标记", "吴乙")
        self.assertEqual(flagged["status"], "已确认")
        self.assertEqual(flagged["标记人"], "吴乙")
        self.assertEqual(flagged["关联复核清单"], "R19")
        self.assertEqual(
            self.store.find("review_handoff", entry["id"])["status"], "已办结"
        )

    def test_flag_checked_against_review_list_snapshot(self):
        self._reassign_r19_to_b2()
        entry, _ = self.handoffs.handoff(8, "检修员-赵丙", origin_segment="B1")
        todo = self.store.find("quality_flag", entry["质检待办id"])
        # 质量标记从入场读数复核清单核对确切读数（快照即清单回执）。
        snapshot = todo["读数快照"]
        reading = self.store.find("raw_reading", 8)
        self.assertEqual(snapshot["传感器编号"], reading["传感器编号"])
        self.assertEqual(snapshot["采集时刻"], reading["采集时刻"])
        self.assertEqual(snapshot["数值"], reading["数值"])
        self.assertEqual(snapshot["单位"], reading["单位"])

        items, total = self.flags.list_entries(filters={"原始读数编号": "R19"})
        self.assertEqual(total, 1)
        self.assertEqual(items[0]["id"], todo["id"])
        items, _ = self.flags.list_entries(filters={"转交编号": str(entry["id"])})
        self.assertEqual([item["id"] for item in items], [todo["id"]])

    def test_resubmit_uses_new_location_and_owner(self):
        # 首次转交时读数仍在 B1。
        first, message = self.handoffs.handoff(8, "检修员-赵丙", origin_segment="B1")
        self.assertEqual(first["接手桥段"], "B1")
        self.assertEqual(first["接手复核人"], "周甲")
        self.assertFalse(first["位置是否变更"])

        # 管理员随后改归 B2，经办人依据退回信息重新提交，记录刷新但待办不新增。
        self._reassign_r19_to_b2()
        again, message = self.handoffs.handoff(8, "检修员-赵丙", origin_segment="B1")
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(again["接手桥段"], "B2")
        self.assertEqual(again["接手复核人"], "吴乙")
        self.assertTrue(again["位置是否变更"])
        self.assertIn("退回原经办人", message)
        todos = [
            row for row in self.store.rows("quality_flag")
            if row.get("原始读数id") == 8
        ]
        self.assertEqual(len(todos), 1)

    def test_handoff_missing_reading(self):
        entry, message = self.handoffs.handoff(999, "检修员-赵丙")
        self.assertIsNone(entry)
        self.assertIn("不存在", message)


if __name__ == "__main__":
    unittest.main()
