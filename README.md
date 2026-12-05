# 桥梁结构监测数据总线服务

接收各桥址传感器上报的位移、应变与振动数据，按桥梁分段和采集周期归集，将分析批次结果推送至第三方评估平台。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 入场读数复核

读数自身不冗余桥段：桥段由传感器「安装桥段历史」按采集时刻定位，采集时刻按班次归入采集区间（夜班 20:00 至次日 08:00，按班次起始日命名）。`GET /api/raw_reading` 支持 `桥段`、`传感器编号`（精确匹配，S01 不会误收 S010）、`采集区间` 以及 `开始区间`/`结束区间` 联合筛选，结果按（采集时刻, id）稳定排序分页；原有字段子串查询条件保持可用。

```sh
# 桥段、设备、采集区间三要素同时约束
curl 'http://127.0.0.1:8000/api/raw_reading?桥段=B1&传感器编号=S01&采集区间=2026-12-01%20夜班'
# 重新定位依据回查
curl http://127.0.0.1:8000/api/review/readings/8/location
# 从旧页（B1 视角）转交一笔读数；已改归它段时依据随结果退回原经办人
curl -X POST http://127.0.0.1:8000/api/review/readings/8/handoff \
  -H 'Content-Type: application/json' \
  -d '{"operator":"检修员-赵丙","origin_segment":"B1"}'
```

同一读数重复转交幂等，只生成一个质检待办（`quality_flag`），待办携带读数快照并关联原复核清单。动作接口 `POST /api/{module}/{id}/actions` 的 body 增加可选 `operator`：旧桥段无权新增标记，仅接手桥段的接手复核人先对 `review_handoff` 执行「确认接手」，再对质检待办执行「添加标记」，标记回执写入关联复核清单与转交单。
