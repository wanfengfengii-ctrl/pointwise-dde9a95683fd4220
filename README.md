# 旧书展览目录（Python + SQLite）

面向旧书展览的双语（甲本中文 / 乙本英文）目录与对勘工作台。馆员按段落和阅读动作
录入双方原书；译校员在两种语言各自的稿中圈定**实际对齐的分句**（可多句并成一组、
可把同句分开译）；交件时审计旧对齐的真实来源支撑；展签只从已确认的公开对齐签发，
并冻结签发当时的双侧公开来历。私人藏家注记与公开输出严格隔离。

仅使用 Python 3.9+ 标准库与 SQLite，无需安装第三方依赖。

## 运行清单

`.pointwise-runtime.json`（`version: 1`、`kind: "web"`）：

| 环节 | 命令（argv 数组） | 说明 |
| --- | --- | --- |
| setup | `python3 -B scripts/setup.py` | 创建 `data/`、初始化默认 SQLite 库并自检 |
| start | `python3 -B app/webapp.py --host 127.0.0.1 --port 8000` | 启动网页服务 |
| verify | `python3 -B -m unittest discover -s tests` | 全部回归；失败时退出码非零 |
| demo | `python3 -B scripts/demo.py` | 起真实 HTTP 服务，端到端演示重校场景并重启读回 |

也可直接：

```bash
python3 -B scripts/setup.py
python3 -B -m unittest discover -s tests -v
python3 -B scripts/demo.py
python3 -B app/webapp.py            # 然后浏览器打开 http://127.0.0.1:8000/
```

`demo` 使用独立数据库 `data/demo-run.sqlite3` 和临时端口，自动启动/重启服务进程，
不影响 `start` 使用的 `data/catalog.sqlite3`。演示断言失败时 `demo` 以非零退出。

## 页面与接口

- 公开页：`/`（展签目录）、`/labels/<展签原号>`（按原号读回展签与冻结的双侧出处）、
  `/public/sources/<A|B>/<原编号>`（只暴露公开来源；私人单元一律 404）。
- 内部工作台：`/staff`（流程总览）、`/staff/entry`（馆员录入）、
  `/staff/editor/A`、`/staff/editor/B`（两侧独立更正、并句、省略）、
  `/staff/align`（圈定对齐）、`/staff/handover`（交件审计与合校办法）、
  `/staff/labels`（签发展签）。
- JSON API 与页面表单共用 `app/domain.py` 同一套业务规则，`scripts/demo.py`
  全部通过 HTTP JSON API 驱动。

## 核心业务规则

1. **录入分层**：`source_unit` 是馆员录入的原书段落（稳定原编号 `A-001`/`B-002`，
   含阅读动作）；`draft_clause` 是各语言校稿分句，`clause_source` 记录稿句到原书
   单元的真实来源链，因此并句（多来源合一）与拆句（一来源进多句）都可表达。
2. **对齐组**：`alignment_group` + `alignment_member`，每侧可含多个稿句；
   同一稿句可属于多个组。含私人注记端点的对齐只能是 `confirmed_internal`。
3. **交件三分**（`audit_handover`）：
   - `bilateral_supported`：旧对齐各侧当前仍有公开、结构未改写的真实来源；
   - `one_side_only`：一侧公开来源仍在，另一侧是私人注记或已从候展稿省略；
   - `ambiguous_recheck`：并句/拆句/同文重复使旧映射不能唯一延续，必须重新看纸本。
4. **合校不冒充旧对齐**：人工选择顺序一致的办法只创建 `lineage='collation_new'`
   的 `COL-xxxx` 新对齐（初始为 `proposed_collation`，纸本确认后才可签展签），
   并通过 `collation_link` 关联旧 `ALN-xxxx`；旧对齐成员与状态永不改写。
   系统不会因两个「回灯」同文或位置相等就自动把合成句对到某个 `Returns`。
5. **展签快照**：`label.provenance_json` 在签发时冻结双侧公开出处
   （书名、公开位置、公开原编号、原文）。之后编辑不影响旧展签；重开数据库后
   按展签原号（`ZP-0001`）读回同一快照。
6. **公开脱敏**：公开网页/API 只读取展签快照与 `is_private=0` 的来源；
   私人注记正文、其逐字位置（阅读序号/定位信息）和可直接定位它的原编号
   （如 `B-002`）不会出现在任何公开输出中，访问其公开追源返回 404。
   甲侧编辑接口 `/api/editor/A` 只加载甲侧数据，测试与演示均断言其响应
   不含乙侧私人注记正文或 `B-002`。

## 演示场景对应关系

`scripts/demo.py` 严格按题面剧本执行并逐项断言：

- 甲本依序录入 `夜船 / 到岸 / 回灯 / 回灯`；乙本录入
  `Night boat / [私人藏家注] / Returns / Returns`（第二条标记私人）。
- 初校：`ALN-0001` 夜船↔Night boat（公开）；`ALN-0002` 到岸↔私人注记
  （内部对照，且尝试登记公开被拒）；`ALN-0003/0004` 两个回灯分别对两个 Returns。
- 先签发 `ZP-0001` 夜船展签；尝试用 `ALN-0002` 签发被拒（409）。
- 甲校把两个同文「回灯」合并为新稿句；乙校从候展稿省略私人注记分句。
- 交件审计：`ALN-0001` 双侧支撑且挂 `ZP-0001`；`ALN-0002` 仅 `public_sides=["A"]`；
  `ALN-0003/0004` 歧义待纸本；合成「回灯」生成待复核项，候选并组为
  合并句 ↔ `B-003/B-004` 两个 Returns；此时不存在任何指向合并句的自动对齐。
- 人工采用并组办法登记 `COL-0001`（待纸本），旧四条对齐原样保留；
  `COL-0001` 未确认前签发被拒。
- 公开首页/展签页/展签 API 均无 `[私人藏家注]` 与 `B-002`；
  `/api/public/sources/B/B-002` 与对应网页均 404。
- 重启服务进程后，按 `ZP-0001` 读回展签与 `A-001「夜船」/B-001「Night boat」`
  的当时双侧出处，审计分类与 `COL-0001` 均持久化。

## 目录结构

```
.pointwise-runtime.json   运行清单（setup/start/verify/demo，argv 数组）
app/
  db.py                   SQLite schema 与连接
  domain.py               全部业务规则与审计/快照/脱敏
  webapp.py               WSGI 路由、服务端渲染页面、JSON API、启动入口
scripts/
  setup.py                本机准备（建目录/初始化库/自检）
  demo.py                 真实 HTTP 端到端重校演示（含重启读回）
tests/
  test_domain.py          领域规则与持久化回归
  test_web.py             WSGI 路由/表单/API/脱敏测试
  test_manifest.py        清单形状、入口存在性与源码语法检查
data/                     运行期 SQLite 与日志（已 gitignore）
```
