# 剧团服装工坊裁剪交接服务

版师用来料量测和量体校样发出固定刀位的单片裁单。场边裁台点收原件，可以在版房停服期间照单落刀。交接员收回首执并结料，缝制员按件号查领衣片。破边、污损等废刀也保留实际占料和现场出处。

## 运行

需要 Python 3.11 标准库和可写的作业目录。两个服务分别监听 `127.0.0.1`，各自使用一个 SQLite 文件。启动时输出包含实际监听端口的单行 JSON。`--port 0` 由系统分配端口。

```sh
python3 -B -m cut.station --db station.sqlite --port 8032
python3 -B -m issue.desk --db desk.sqlite --station-db station.sqlite --shift Saturday-AM --port 8031
```

可分别停止和重开两端。重开时使用原文件路径，登记、有效锁、原执和历史会继续保留。版房核收可在裁台 HTTP 服务停服时读取同机上的裁台库。两份文件需要允许 SQLite 建立回滚日志，版房对裁台原档须有读写权限，以便原子标记回库。环回演练使用由作业人员转递的冻结件和两份本地原档。

```sh
python3 -B check_project.py
python3 -B -m examples.workday
```

`check_project.py` 由平台在物化时提供，运行 `tests` 包的完整回归。也可直接执行 `python3 -B -m unittest discover -s tests -t . -v`。演示与回归都在各自的临时目录运行。`examples/workday.json` 是演示使用的原始来料、校样及裁单输入。

## 一班的工作顺序

1. 版师以量测登记布卷。宽长、经向、条纹周期和疵点随卷号保存。
2. 以量体结果登记尺码和纸样。新版校样用新 `pattern_id`，已发裁单仍指向原校样。
3. 用一个矩形申请裁单。版房按经向、尺寸、两轴边界和条纹相位核准，再核对疵点与占料。有效锁和冻结件一次提交。
4. 裁工向裁台转递版房返回的完整冻结件。实收确认后，裁台独立作业。
5. 裁工提交所用刀位，裁台只接受原件中的完整矩形。原参重投拿回首执。
6. 若裁件破边或污损，裁工按 `cut_id` 另记废刀并取原废刀执。
7. 交接员提交裁单号、现场首执与处置。废刀须一并提交原废刀执。
8. 版房核对现场原档，写回库标记，记实耗并解除该单有效锁，签存交接件。
9. 缝制员按件号查回。`piece_id` 有值的为可领衣片。交接员可在版房内部以 `accept.history.list_shift_handovers` 按固定班次查回。

## 公开 JSON 接口

POST 使用 `Content-Type: application/json`，正文为对象。下表中的原件与原执均直接使用对应 API 的完整返回对象。

| 端点 | 请求字段 | 成功结果 |
| --- | --- | --- |
| 版房 `POST /rolls` | `roll_id`, `width`, `length`, `grain`, `stripe_period`, `flaws` | 冻结卷档 |
| 版房 `POST /patterns` | `pattern_id`, `piece`, `size`, `width`, `length`, `grain`, `stripe_offset` | 冻结校样 |
| 版房 `POST /cut-tickets` | `ticket_id`, `roll_id`, `pattern_id`, `placement` | 冻结裁单，含 `pattern`, `phase`, `span`, `hold_id` |
| 版房 `GET /cut-tickets/{id}` | 裁单号 | 原冻结裁单 |
| 裁台 `POST /intake/cut-tickets` | 完整冻结裁单 | `intake_id` 和 `ticket_id` |
| 裁台 `POST /cuts` | `operation_id`, `ticket_id`, `placement` | 实刀原执，含 `cut_id`, `intake_id`, `placement`, `span` |
| 裁台 `POST /spoilages` | `operation_id`, `cut_id`, `reason` | 绑定原实刀的废刀原执 |
| 版房 `POST /settlements` | `ticket_id`, `cut_receipt`, `disposition`，废刀时附 `spoilage_receipt` | 冻结交接件，含来源、班次、实耗和释放区间 |
| 版房 `GET /handovers/{id}` | 交接件号 | 原交接件 |

`grain` 为 `along` 或 `across`。校样的 `width` 和 `length` 是模板尺寸，`across` 将两者交换后映射到幅宽和沿卷方向。刀位 `placement` 的字段为 `x`, `y`, `width`, `length`, `grain`，其中宽和长已按布面方向表示。刀位经向与布卷、校样须一致。x 从布边起沿幅宽，y 从卷首零线起沿卷。坐标和尺寸用整数格，两轴检查半开边界。布幅锁料按整个沿卷带 `[y, y + length)` 计算。`flaws` 由 `[start, stop]` 数组组成，每项仍表示半开区间，`[]` 表示无疵点。登记时将疵点按起止排序去重。相位是 `y % stripe_period`，须等于校样偏移。锁料、疵点和结转实耗都允许端点相接。

`disposition` 为 `good` 或 `spoiled`。合格请求可省略 `spoilage_receipt` 或传 `null`。合格交接含 `piece_id`，废刀交接的该字段为 `null`，两者均记录原实占。交接件包含冻结裁单、实刀、废刀凭据（如有）、`actual_use` 和 `released`。全幅带固定刀位的整刀实耗等于本单锁料，`released` 为空。操作号分别在落刀、废刀入口内唯一。实收号、锁号、交接件号及可领衣片号沿用裁单号，实刀号和废刀号沿用各自操作号，各类编号按字段区分。标识符接受 1 至 120 个英文字母、数字、点、连字符或下划线，首字符为字母或数字。

首办和同参复领返回 200。非法量测或请求结构返回 422。超出幅面、错纹、碰疵、碰锁、碰已耗、同号异参、已实办、缺失现场凭据或错绑返回 409。拒绝的签发和落刀申请可以更正后重新提交。未知查回号返回 404。错误正文包含 `error` 和 `message`。

## 试用裁单与续办口径（交付说明）

版房在原 `POST /cut-tickets` 请求加 `instrumented: true` 即签发可选试用单，试用资格随冻结件发行并可按号读回；省略或传 `false` 为普通单，普通冻结件与历史响应字节不变。同号改换已签发的试用资格按同号异参返回 409。试用裁台以 `--blade-port` 指向模拟裁机，以 `--channel-policy` 选择全场统一续办口径，默认 `drain`，可选 `isolate`；普通单和旧件不需要裁机，照常办理。

全场统一续办口径：

- `drain`（默认，排空旧通道）：续办先关闭当前旧通道，关闭后该通道的迟到指令一律 409；已入队的旧令保留落刀资格，裁台在全部旧令结束（`quiescent` 为真）前只返回 202 `{"operation_id", "status": "pending"}`，不发新令。旧令落成的实刀由裁台读回刀序与实际刀位并结为唯一首执。
- `isolate`（隔离旧通道）：续办关闭旧通道并使未落刀的旧令立即失格，`quiescent` 直接为真；已落刀的事实保留。确认此前未落刀且旧令已不能再落后，同号同参才在新通道重发，形成唯一实刀。

两种口径都满足：模拟裁机的落刀指令不去重，裁台自身负责核对；只要旧令仍可能落刀，续办返回 202；只有核实此前未落刀且旧令已不能再落，才允许重发。裁机一次只承接一个待核试用刀，待核刀的终局及实刀证据在裁台 SQLite 持久留存前，其他试用单不能推进设备，也不能覆盖最近实刀。终局首执沿用普通首执字段并附 `device_proof`（设备实际刀序 `sequence` 与裁机读出的完整实际刀位 `placement`），记录裁单号、操作号、设备刀序和实际刀位；首执成件后同号同参失答或重开只补记或复领该固定首执，不再次落刀。同号异参（含已受理操作号改参）返回 409。

版房结料沿原 `POST /settlements` 入口，先核对试用标识、裁台原档与 `device_proof`：试用单缺证据、证据与原刀位不符、串单（他单首执）或普通单附带设备证据均返回 409 且不结料；签交件原样保留实刀证据，可从 `GET /handovers/{id}` 查回。缺证、串单和已受理号改参均为 409。模拟裁机接口、夹具失答演练与环回启动见 [INSTRUMENTED.md](INSTRUMENTED.md)。


完整回归使用固定量测、刀位、班次和操作号，覆盖边界相接、穿疵、锁料及实耗冲突、离线重开、错位、废刀、外单凭据、历史查回和失败回滚。失答案例观察已提交的首执后关闭尚未读取响应的连接，再重开裁台复领。
