# 刮刮券来历、库存交割与兑换演练

一个零第三方依赖的本地 Python + SQLite + 原生网页演练系统，覆盖：

1. **材料登记**：来料批次、数量、消耗。
2. **密封来源与封包印制**：本地测试适配器签发独立来源、补种记录和连续使用见证；服务只信签名来历，不按暗码“长得随机”判断来源。
3. **库存交割**：封条、原批次/独立来源核验、库房交接单、柜台收货回执。
4. **顾客领取与兑换**：公开票号可查询，暗码只存 HMAC 指纹；兑换记录对暗码指纹加唯一约束。
5. **事故更正**：同备份导致双机共用旧段、确认重印后，已兑现/已领取/未领取券分别处理；回执可只改指向另一叠，原叠留查但不再算该柜台已签收。

## 运行

需要 Python 3.11+，无需安装依赖。

```bash
# 终端完整演练（默认写入 data/demo.db，并重置该演练库）
python run.py demo

# 或使用模块入口
python -m coupon_demo demo --db data/demo.db

# 本地网页/API（以下两种等价；无参数默认启动 127.0.0.1:8000）
python run.py
python run.py serve --db data/demo.db --host 127.0.0.1 --port 8000
# 或允许端口映射/预览：./start.sh（默认 0.0.0.0:8000，可用 PORT 覆盖）
# 打开 http://127.0.0.1:8000
```

运行测试：

```bash
python -m unittest discover -s tests -v
```

网页右上角可点 **“一键完整演练”**。印制结果会一次性显示几张演示暗码，用于模拟实物覆盖层；通用状态接口和页面不会返回顾客提交的暗码或暗码指纹。

## 业务结论：恢复后哪一叠能发到柜台？

不是简单按“甲机/乙机”或公开票号判断，而是同时满足：

- 来历为以下之一：
  - 亲眼见证装入的**全新独立来源**；或
  - 有旧机专属连续签名见证 + 完好实物封条 + 旧交接单齐全，从而保住的**可证原批次**；
- 该段没有被确认两机共用并重印，券暗码没有跨叠重复；
- 封条完好；
- 库房交接完成，且该叠持有当前有效的柜台收货回执。

因此：

- **新种子站优先路径**：冻结两机旧段后，乙机用新独立来源印出的新叠，在封条和柜台签收齐全后可以发。甲机昨夜旧叠不会被新种子“补证”，仍须旧柜核验和交接单补齐。
- **旧柜优先路径**：若末份甲机专属连续记录和封条核验通过，且之后旧交接单齐全、没有乙机同段重印，甲机实名预订叠可以交割/发给已预订顾客；乙机临时活动券在独立来源建立前不能借用旧段形成可收兑券。
- **一旦确认乙机已从同一旧段印过同一段**：甲、乙两叠的重叠暗码不是两张独立券。未领取券隔离，已领取未兑现券冻结核查，已兑现福利保留原记录且不能靠重启/重开软件再发一份。
- 更正柜台回执指向另一叠后，原叠仍可继续查验，但没有当前有效回执，不能当成该柜台已经领走的券。

一键演练最终可交割的是干净独立叠 `STACK-HAPPY` 和事故后新来源/回执更正叠 `STACK-B-NEW`；`STACK-A-RESERVED` 与 `STACK-B-OLD-REPRINT` 均在核查/隔离中。

## 两种后续的更正矩阵

| 券在发现问题时的状态 | “旧交接单后来齐全” | “确认另一台已重印同一段” |
| --- | --- | --- |
| 未领取（`printed`/`reserved`/`in_inventory`/`at_counter`） | 补交接链；无重印时转 `at_counter`，可正常领取 | `quarantined`，建独立来源换发单，不得发柜台/顾客 |
| 已领取、未兑现（`claimed`） | 补记 `late_handoff_regularized_claimed`，持有事实有效 | `review_hold` + `reprint_claimed_freeze`，冻结兑换并建更正/换发单 |
| 已兑现（`redeemed`） | 兑换和福利记录不变 | 状态仍为 `redeemed`，更正为 `honored_no_reissue`；不建自动换发单，重启数据库也不能二次兑现 |

## 主要本地 API

所有写接口均为 JSON POST；错误返回 `{ok:false,error,message,details}`。

- `POST /api/materials`：登记来料。
- `POST /api/backups` / `POST /api/backups/restore`：建立/恢复共用备份。
- `POST /api/station/new-seed`：新种子站：装独立源并冻结旧段。
- `POST /api/station/old-cabinet`：旧柜核验封条和旧机专属连续见证。
- `POST /api/packets/print`：封包印制并签发连续使用见证。
- `POST /api/handoffs`、`POST /api/handoffs/{id}/complete`：交接单与“后来齐全”。
- `POST /api/deliver`：正常库存交割和柜台签收。
- `POST /api/coupons/{ticket}/claim`：柜台领取；`.../legacy-claim`：补录回执未全前已发生的领取。
- `POST /api/redeem`：顾客暗码兑换。请求暗码不会回显或写审计。
- `POST /api/segments/{id}/witness`：把段见证更正为两机共用/确认重印，并自动办券更正。
- `POST /api/segments/{id}/confirm-reprint`：根据双机签名见证和重复暗码指纹认定重印。
- `POST /api/receipts/{id}/retarget`：只把柜台回执当前指向改成另一叠，保留原叠审计。
- `GET /api/state`：读取完整公开状态（暗码和暗码指纹已从见证读模型中脱敏）。
- `GET /api/evaluate?ticket_no=...&counter_id=...`：查看某券能否领取/兑换及阻塞原因。
- `GET /api/segments/{id}/continuation?machine_id=...`：该机器能否继续原段。

## 设计说明

- `LocalSealedSourceAdapter` 使用本地 HMAC 密钥模拟密封源的签名；真实系统应替换为 HSM/密封服务的验签客户端。服务不把“数值看起来随机”作为来历证明。
- 明文暗码只由印制结果/一次性打印清单返回；数据库仅保存 HMAC 暗码指纹。
- `redemptions.secret_hash` 有唯一约束，因此同一暗码即使贴在两个不同公开票号下，也只能成功兑现一次。
- SQLite 文件持久化；“重开软件”只会重新读取已提交的兑换和更正记录，不会重置福利状态。

# 儿童训练营：结课证据与下一轮课料核拨

`coupon_demo/training.py` 与 `training_store.py` 在同一个 SQLite 库里实现训练营子系统，与上面的刮刮券表互不影响。跑演练：

```bash
python run.py training-demo
python -m unittest tests.test_training -v
```

## 业务结论：两间店领走一样多的券，赞助商该给哪台下一轮课料？

**领券数量不参与决定。** 赞助商只认“班确实教过”的结课证据，且一次课程的可核责任范围内必须同时绑定三件事实：

1. 真实交割（`settlement_ref`）；
2. 成功兑现的兑现联（只存 HMAC 指纹，写入 `camp_stub_nullifiers` 全营地唯一约束）；
3. 当班老师签的完成事实（`teacher_signature_ref`）。

因此“给谁”取决于**证据归属与所选核拨模式**，而不是发了多少券：

- **按店核拨（`per_store`）**：课料只跟着可归属到该店的完成单发。店可单独承诺自己的下一场（须先签同场地承诺），但**不能用未归属的营地合计结果弥补自己的缺证**；旧联合结课（查不到谁实际教）按店申请一律 `attribution_blocked`。
- **营地共领（`joint_camp`）**：两店共同签的一次受领办全营课料，允许用已证合计条（含无店别的旧联合记录）兑现；但凭条必须查到**两家都已承诺同一共用场地/周次**，下一场走同一套共用教具与签场，单店不能擅自提料。

## 关键不变量

- **兑现联单花**：同一兑现联（或其副本、或换一个可另编的课号重试）在 `camp_stub_nullifiers` 上只能成功一次；成功后再提交返回 `stub_already_spent`，且重启数据库仍然拦截（见 `test_slip_nullifier_survives_restart`）。
- **换柜/审览不生量**：柜台签名副本与相同兑现联不能多产生一份完成量——结课以兑现联指纹为唯一锚点，与柜台回执份数无关。
- **旧联合记录不可摊派**：`legacy_joint=True` 的课程 `store_id` 必须为空；试图在开课阶段就填单一店会被拒，营地只登记合计完成。
- **周五压力例**：仅剩一箱含两类、可按用途分开的公用备品（`camp_stock_lots.separable=1`）。按店模式下两店都不能把它锁走（订单进入 `queued:shared_separable_box_not_lockable_per_store`），有另行签收资格的晚班走 `disburse_evening_qualified` 从常规库存领；共领模式下整箱实交到共用场地（库存位变为 `venue:<场地>`），晚班单店单只能排队在后（`queued:evening_single_store_order_after_joint_receipt`）。
- **现物欠领**：适龄课料被真实领光时，完成结果仍然成立，`fulfilment_state` 置 `backordered` 并开 `camp_backorders`；补货后 `fill_backorder` 结清，完成记录复位为 `honored`，完成事实从不被撤销。
- **最小披露**：`sponsor_view()` 只给按适龄类别/店别或营地合计/粗粒度日期桶的聚合数；不含票号、暗码、联指纹、名单、柜台号或个体时刻，并带 `privacy_check.clean` 自检。申领方自己的凭条用 `claimant_receipt()`，同样不含孩子身份与个体时刻。

## 训练营 API（JSON POST，另有只读 GET）

- `POST /api/training/stores`、`POST /api/training/materials`、`POST /api/training/materials/{id}/stock`
- `POST /api/training/lots`：登记可/不可按用途分开的备品箱。
- `POST /api/training/courses`：开课；`legacy_joint=true` 时不得带 `store_id`。
- `POST /api/training/commitments`：店别对共用场地/周次的下一场承诺。
- `POST /api/training/courses/{id}/completion`：提交三合一结课证据与兑现联；联复用返回 409 `stub_already_spent`。
- `POST /api/training/disburse/per-store`、`.../evening`、`.../joint`：三种受领通道。
- `POST /api/training/backorders/{id}/fill`：补货后结清欠领。
- `GET /api/training/sponsor-view`：赞助商最小披露投影。

