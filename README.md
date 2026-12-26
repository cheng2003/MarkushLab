# MarkushLab · 小分子专利工作台

输入带编号的结构清单，设计一个或多个 Markush 通式，逐个检查每个分子从哪里来、各变量分到哪些原子，再把已确认的内容写进 Word。面向需要反复核实结构、来源和版本的撰写流程。

```mermaid
flowchart LR
    A[CSV / Excel] --> B[输入检查]
    B --> C[已有通式 · 代表分子 · 自动设计]
    C --> D[匹配预览与片段选择]
    D --> E{逐号核对}
    E -->|歧义或例外| D
    E -->|保存新稿| F[取代基表与正文]
    F --> G[Word 与结构对象回读]
```

## 两个容易漏掉的错误

| 看起来正确 | 实际应当发现 |
| --- | --- |
| 输入三条，生成三条 | 其中一条被别的组合代替。必须报告漏掉编号 2 和多出的结构。 |
| 两份结构集合完全相同 | 一对立体异构体交换了编号。两个编号都要报错。 |

从 [两个合成反例](tests/chemistry/test_chemistry.py) 和 [化学计算入口](markush/chemistry.py) 开始读。再看 [版本与事务测试](tests/projects/test_stage1_transactions.py)，了解重复提交、旧版本和写入失败怎么处理。

## 本机试用

以下命令在 Windows PowerShell、Python 3.12 和 Node.js 24 环境中使用。在项目根目录运行，首次安装依赖需要可用的包源。已有完整离线安装包可直接走 [离线安装](docs/DEPLOYMENT.md)。演示不需要模型凭据或公司账号。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
npm.cmd ci --prefix frontend
npm.cmd run build --prefix frontend
.\.venv\Scripts\python.exe -m markush --data .\instance\demo serve --port 8766 --local-preview --local-only
```

打开 [本机工作台](http://127.0.0.1:8766/)。新建演示项目，以下内容保存为 UTF-8 的 `demo.csv` 并导入。

```csv
no.,SMILES
1,Fc1nccc(C)c1
2,Fc1nccc(CC)c1
3,Clc1nccc(C)c1
```

选择自动设计，查看基础稿和逐号回拼，检查整稿还原是否为 3 / 3。进入取代基核对，核实每个编号对应的基团，再选择变量导出 Word。可对照 [从合成 CSV 到 Word 的浏览器脚本](frontend/tests/stage-02.spec.js)。该脚本另行开启分层功能，使用独立的临时项目。

## 多人写同一份稿

在另一个标签页退出或换号后，请刷新工作台，核对当前账号再继续。接手同事的现有技术对照时，使用自己的账号重新试算后再另存。

账号模式下，项目创建人或系统管理员可以邀请同事。加入项目后，大家都能在开放的功能内写稿、另存和确认具体版本。一个人也能完成这些操作。确认记录只说明谁核对了哪一版、核对了什么。需要另一位同事复核时，仍须由对方实际核对。

只想比较内容时，打开历史版本即可。确认恢复会给全组换一份当前稿，旧稿仍在历史中。看到待接手的首稿时，先查看来源和候选，再决定是否用自己的账号建稿。详见[协作与访问](docs/BUSINESS_RULES.md#保存任务和访问)。

## 阅读路线

要改动一个功能，先在业务规则中找对应的正反例，再顺着架构表找到请求入口、计算和保存位置。完成后用 `python -m scripts.workflow plan` 查看变更和必跑项，再按开发文档验收。运行环境与检查工具分开安装，普通使用和离线交付不需要安装前端类型检查工具。

- [架构](docs/ARCHITECTURE.md) 说明请求从哪里进，预览、写入和导出怎样共享证据。
- [业务规则](docs/BUSINESS_RULES.md) 说明覆盖、归属、例外和人工确认分别保证什么。
- [开发与验收](docs/DEVELOPMENT.md) 给出快检、分层回归和独立评审方法。
- [部署与恢复](docs/DEPLOYMENT.md) 说明账号、离线包、版本切换和数据恢复。

应用使用 React、Ketcher、FastAPI、RDKit、SQLite 和 python-docx。项目代码负责工作流、候选约束、核验、版本与交付集成。分子计算、结构编辑器、框架和可选模型各有上游实现。启发式搜索有预算，未搜索完的范围不能宣称已完整覆盖。专业人员仍须核实取代基归属、权利要求范围和新颖性。

使用外部建议时，项目、授权或依据变化可能中止请求。请重新核对当前稿件和材料后再发起。已交付的内容无法撤回，详见[模型与人工判断](docs/BUSINESS_RULES.md#模型和人工判断)。

本地演示只使用上面的合成样本。仓库历史、其他数据、第三方资源和截图能否再分发需分别核实。


参与开发先读 源码根目录的 `AGENTS.md`。在正式服务之外开独立工作树，使用合成样本，按[开发与验收](docs/DEVELOPMENT.md)保存修改前后的证据。

交付前在开发检出中按[部署与恢复](docs/DEPLOYMENT.md)演练增量更新和程序回退。保留受审提交、制品摘要及未验证事项。
