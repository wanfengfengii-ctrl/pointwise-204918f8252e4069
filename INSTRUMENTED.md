# 试用裁单与模拟裁机

## 裁工和交接员的接口

普通业务见 README.md。版房在原 `POST /cut-tickets` 请求加布尔字段 `instrumented: true` 发试用单。试用资格随冻结件发行和按号读回。省略该字段或传 `false` 均为普通办理，普通冻结件和历史响应仍按原样读回。同号改换已经签发的资格属异参。裁台收取完整冻结件，落刀沿用 `POST /cuts` 的 `operation_id`、`ticket_id`、`placement`，其中刀位仍须与冻结件完全一致。试用裁台用 `--blade-port` 指定模拟裁机的环回端口。普通裁单照原方式办理。

裁机一次只承接一个待核试用刀。`POST /cuts` 的待核响应返回 202，至少含 `operation_id` 和 `status: pending`。试用首执沿用原 `cut_id`、`operation_id`、`ticket_id`、`intake_id`、`placement` 和 `span`，另附 `device_proof`。其中 `sequence` 是裁机实际刀序，`placement` 是裁机读出的完整实际刀位。失答后原号同参可续办，首执一旦成件，复领的正文固定。全场采用的续办口径在交付说明中公布。

交接员把完整首执作为原 `POST /settlements` 的 `cut_receipt` 提交。试用交接件沿用原有 `cut_receipt` 字段，其中保留 `device_proof`，从 `GET /handovers/{id}` 可按原样查回。证据来自裁台已经留存的原档，另一张试用单完成后，先前实刀仍可结料。普通合格衣片和废刀沿用原处置。

## 裁机 HTTP

`python3 -B -m cut.blade_sim --db blade.sqlite --port 0` 启动模拟裁机，它和版房、裁台各用自己的库。回包首行给出端口。以下请求仍使用 JSON 对象。

| 接口 | 数据和行为 |
| --- | --- |
| `GET /state` | 返回 `sequence` 和 `last_cut`。新练习从 `{"sequence":7,"last_cut":null}` 开始。实际落刀使刀序增加一位，`last_cut` 只留 `sequence` 及 `placement`。读取不推进动作。 |
| `POST /strike` | 收 `channel` 和 `placement`。`channel` 是调用方提供的传输通道标识，格式沿用工坊标识。成功返回同 `last_cut` 格式的本次实刀。对未关闭通道重复发送相同指令可以再次落刀。设备没有按裁单号或业务操作号查询的入口。 |
| `POST /close-channel` | 收 `channel` 和 `mode`，后者为 `drain` 或 `isolate`。返回 `channel`、`mode`、`quiescent`。无论哪种口径，受理关闭即拒收该通道后来抵达的指令，迟到提交返回 409。`drain` 保留已排队动作的落刀资格，只有它们均结束时 `quiescent` 才为真。`isolate` 使该通道尚未实办的动作失格，`quiescent` 返回真。两种方式均保留已落刀事实。关闭事实重开后仍有效。同通道同口径可再查关闭结果，改口径返回 409。 |

## 失答演练

夹具操作者使用以下控制接口。裁台的业务调用只使用上表三个裁机接口。

- `POST /fixture/arm` 收 `{"mode":"queue"}`，令下一次有效落刀调用入队后失答。`POST /fixture/advance` 传 `{}` 推进一条仍有资格的队列指令，返回 `{"cut":<实际一刀或 null>}`。
- `POST /fixture/arm` 收 `{"mode":"drop_after"}`，令下一次有效调用先落刀，将该连接挂起，随后关连接而不给回包。操作者可在看到设备序位推进后用 `POST /fixture/release-reply` 传 `{}` 关闭该回包，未释放时夹具至多等 15 秒。
- `POST /fixture/arm` 收 `{"mode":"drop_before"}`，令下一次有效调用未入队即失答。每次布置只影响下一条有效指令。正常调用即时落刀。

沿用 `examples/workday.json` 的两笔合法裁单位置来办试用，FIRST 在 [2,4)，SECOND 在 [6,8)，操作号分别用 C1 和 C2。C1 在刀序 7 发出后失答。若已排队，重复办理时仍有旧令可落就报待核。排空口径下可让旧令落成第 8 刀。隔离口径下，旧令先被撤去时，由后续合法重发形成第 8 刀，释放旧队列不会再落。已在隔离前落刀的场景仍只认原第 8 刀。压前失答且没有可迟到的旧指令后，同参也能续办至唯一实刀。

另以压后失答演练裁台重开。C1 已落刀但证据未持久保全时，C2 不推进设备。恢复 C1 后办 C2，再凭 C1 核收，仍能查到 FIRST 的第 8 刀及原位置。把 C1 的设备证据移除或用 C2 原执交 FIRST 均应拒绝，且不为 FIRST 结料签交。

## 运行

`python3 -B -m examples.blade_probe` 验证并打印设备端的排空、隔离和失答结果。现有工作日命令继续演示普通签交。`.pointwise-runtime.json` 的 API 启动项准备三个环回进程，标准输出显示版房、裁台和模拟裁机端口。`readiness_path` 读取版房预置普通裁单。`version` 为 1，`setup` 是准备命令列表。`start`、`verify`、`demo` 是参数数组，预览入口用 `${POINTWISE_HOST}` 和 `${POINTWISE_PORT}` 接收地址和端口。交付后的核验应保留完整原回归及失败退出码，并核对试用续办与签交。演示展示失答后查回的实刀首执和交接件。
