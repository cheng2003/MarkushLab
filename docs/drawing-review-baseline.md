# 手绘通式拆分回归

本组只用人工构造的输入。历史输出用于找变化，分子归属和连接方向由独立断言检查。对多个合理切口，测试只约束本例给定的意图。不能据此替他人确定默认偏好。

## 运行

在待测代码根目录使用已装项目测试依赖的 Python，输出目录选择仓库以外的本地目录。脚本按当前工作目录导入应用，可从同一个脚本目录对旧版、开发版分别运行。每次使用独立输出目录。

```powershell
python -B -m pytest -q -p no:cacheprovider tests/test_drawing_diagnostics.py tests/test_drawing_review_probes.py tests/test_drawing_scratch.py
python -B scripts/replay_drawing_review.py ../drawing-reference --check-original
python -B scripts/replay_drawing_review.py ../drawing-observed --trace --compare ../drawing-reference/summary.json
foreach ($case in @("12", "400", "complex")) {
    python -B scripts/benchmark_drawing_review.py $case
}
```

- `--check-original` 仅用于确认 2e2c47a 的历史现象。后续修复引起的历史计数变化不应被写回长期验收条件。
- `--compare` 逐场景比较全部试算输出的摘要，包括候选、排序、自动分配、分组、排除、历史提示及待核对原因。后续有意改变行为时先去掉此项，检查差异并补充新的业务断言。
- `--trace` 需要包含诊断代码的版本。导出的 CSV 均为模拟输入。12 条的静态重放直接把 012 放入保护列表。真实的锁定、批选、恢复过程在接口测试中执行。
- 耗时脚本在 Windows 和带有 /proc 的 Linux 上运行，使用临时数据库和本地 TestClient。每组独立进程，第一次导入为冷，第二次使用同一进程的新项目为热。不含登录、启动、前端绘制或模型。每 20 毫秒采样进程驻留内存。

## 诊断读取

已获项目访问权限的用户可读取 `GET /api/projects/{project}/jobs/{job}/drawing-diagnostics?line=13`。省略行号返回全部行，行号包括表头。通常通过具体任务定位，避免只按相同编号查找不同批次。无历史观测时返回 `available=false`，不重新试算。

- 任务标识、试算版本、父版本、通式摘要和行号决定读取范围。锁定来源取自该父版本的决定记录。仅改标题且满足草稿复用条件时，`reused_from` 指向先前的任务。
- `stages` 按生成、等价、历史、中间直连、补切口、批选、最终返回排列。保护、无效输入和预检拦截只记录实际经过的步骤。可变连接位置记录最终落点，未逐个展开子通式的内部阶段。
- `changed_sites` 记录各位点取值集合的变化。若仅组合关系改变，`choices_changed` 也会为真。片段摘要按已有项生成，须结合通式、变量组、连接端和构型使用，不能单独作为化学等价证明。
- `rebuild` 统计候选生成时实际执行的回拼，可能含重复尝试。`observed=false` 表示该层没有观测，不能认作回拼失败。最后保留的选项仍需保存核验和原子归属检查。
- 自动作答预算、候选搜索不完整和绘图异常分别在 `drawing/assist` 的问题列表、`search_limited` 状态和 `DraftRenderingError` 验证。三者不能混用。

## 新反馈如何进入回归

1. 找出用户能描述的最小差异，构造同类模拟输入并明确可接受切口、固定归属、禁止互换项。无法确定的业务偏好单列待确认。
2. 保留一个应成功的对照和一个相似但必须拒绝的反例，再交换行序、原子起点或远端位点。涉及锁定时走一次实际保存和恢复。
3. 逐条检查原输入原子、连接点和回拼。涉及图形时回读实际导出对象。首次出现差异的环节与最终表现分开记录。
4. 修复后保留长期断言，历史复现只作对照。独立 F/Cl 位点、简单相邻环和三原子单端片段的验证代码只在测试内运行。

## 局部等价交换回归

```powershell
python -B -m pytest -q -p no:cacheprovider tests/test_local_port_equivalence.py tests/test_drawing_diagnostics.py tests/test_drawing_review_probes.py tests/test_drawing_batch.py tests/test_drawing_rematch.py
python -B scripts/replay_drawing_review.py ../drawing-local-ports --trace
```

- 比较历史和当前版本时分别运行一次重放。历史版用独立目录。仅在相同预期的版本之间使用 `--compare`。第一批基线与第二批之间预期只有 `remote`、`bridge`、`6`、`7` 四组的最终结果变化。
- `remote` 的六行依次保留 2、3、3、3、2、2 个切口。R4、R5 只改变编号，R1、R2 的实际分界与原子来源应与未归并结果一致。`bridge` 的四行分别保持 R13 的氧桥或硫桥和两对端基的归属。5、6、7 对独立位点各保留一个通过核验的代表。故意锁定一对时，其他可证明独立的位置仍可归并。
- `factored_sites` 表示在组合候选前已经逐位排序的位点。此时 `candidates.count` 记录实际生成的完整候选数。`permutations.count` 是局部各组的理论排列数之积，`generators` 是实际用于比较的非恒等局部重编号数。两者都不是需要用户选择的切口数。
- 按当前通式中的数字编号排序。没有数字的同类字母别名按已保存通式的原子顺序。普通 H 优先，其余依次比较重原子数与统一端点后的异构结构键。已核验的历史选择优先于默认排序。指定的构型、锚点、约束和多端连接关系必须保留。
- 比较自动分配和手绘试算时，关闭额外的切口偏好。另行启用偏好，检查单键直连和末端 H 在符合条件时可以补回。保存、重开、交换或撤回后对照已选的实际片段及来源原子。不要依赖临时选项号判断同一切法。
- 新诊断的 `errors` 只记录阶段、函数和异常类型。旧任务可能缺少阶段。检查失败、有限搜索未完成、找不到历史选择和实际存在多个归属应分别处理。任何未完成的候选集都不能据以自动确定唯一结果。

## 第三批　相邻母核位点共同成环

用 `python -m pytest -q tests/test_adjacent_rings.py tests/test_feedback_followup.py tests/test_feedback_1222.py` 检查来源、构型、手动交换和导出。在本地隔离工作区运行 `frontend/tests/workspace-feedback-1222.spec.js` 中的相邻环用例，检查试算、核对表、汇总、正文与导出选择。

- 两个不同的母核原子必须由原键直接相连，母核外的双端片段必须能在两端之间确定唯一通路。侧支上另有小环可以保留。非相邻桥、三端网络和路径中有两条可选路线的片段继续使用原类别。同原子成环单独验证。
- 取 `series("adjacent")` 的前三行。001 的氧靠近氨基一侧，002 靠近腈基一侧，003 不含氧。每行保留两个来源位点，核对表显示一个联合列，Word 只出现三个完整五元环。加入 `NC(C)C(Cl)C#N` 后只有独立取值行使用 R6、R7 两列，其余三行仍使用联合列。
- 004 和 005 有明确且不同的构型。颠倒输入顺序、改变原子遍历起点或重复输入后，逐行构型和归属仍须一致。原始构型缺失单列提示，不能因此要求选切口。
- 检查点选环后原图的两个母核原子。只有原子对应唯一时才分开标注 R6、R7。对于可互换的对称环，保存反向选择后保留每行的方向，汇总仍按同一个环计数。两条独立支链不能借用这项交换权限。
- 从可编辑 Word 读取实际嵌入的 CDX，按图面左右波浪标记恢复端序，检查两处端点之间的原键和环大小，再用已知的母核其余部分拼接并逐编号比对异构结构。单看对象数量或回拼通过不足以证明方向正确。
