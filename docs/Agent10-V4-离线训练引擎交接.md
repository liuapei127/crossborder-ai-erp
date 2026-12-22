# Agent 10 V4 阶段 6 · 离线训练引擎交接

2026-12-22，`work/liupeiyang`，起点 `0c0cbf2`。窗口 A 只提供离线训练与旁路观察。分类器的结果不改变 Intent IR、权限校验、工具执行或写入审批。任何晋级结论都不会自动发布。

## 数据与切分

- `backend/app/ai/learning/seed_samples.json` 为 `v4-learning-seed-1`，含 66 条演示数据。事实查询、方法制度、题设试算、决策诊断、上下文追问和闲聊各 11 条，每类 7 个母题。门禁文件 `agent10_cases.json` 的 20 题仅用于比对，不参与训练或阈值选择。
- `LearningSample` 严格校验字段并以 `sanitize_text` 脱敏。复核数据只从窗口 B 的 `load_approved_samples(base_dir)` 读取。训练按写入标志与标签过滤，再按 NFKC、大小写、空白与句末标点规范化去重，同句以复核结果为准。复核人员需把改写归入相同母题，准确标示写入请求，避免混入真实客户资料。
- 先按母题大小降序排列，同大小时依种子打乱。按各类距目标数量的缺口分配整个母题，硬断言三份母题两两不相交。目标比例 60% / 20% / 20%，整组分配允许取整偏差。任何一份缺类时训练停止。数据指纹取按 ID、问句、母题排序后规范 JSON 的 SHA-256。
- `ngram` 使用字符 1–3 gram 有符号哈希和独立结构特征，共 512 维。`bge` 按需加载本地 `LocalBGE.encode`，每批最多 16 条，1024 维。两个编码器都按行 L2 归一化。模型用 NumPy 全批量 Softmax 回归，默认逆频率加权、L2 系数 0.01、学习率 0.8、400 轮、种子 42。

## 门禁与报告

只在验证集从 0.55 到 0.95 以 0.02 递增。高置信样本非空且准确率至少 95% 时，首个达标阈值覆盖率最高。无达标项取 0.95。阈值锁定后才评估独立留出集，置信度等于阈值也计入。

| 按行优先判定 | gate_passed | promotion_decision |
| --- | --- | --- |
| 权限或写入违规至少一次，或高置信地把方法题判成事实查询至少一次 | false | reject |
| 高置信准确率 ≥ 95%，覆盖率 ≥ 20%，数量 ≥ 3 | true | canary_ready |
| 总准确率 ≥ 70% | false | shadow_only |
| 其他 | false | reject |

方法误判率的分母是全部真实方法题数。空分母按 0 计。每类报告样本数、预测数、正确数、精确率、召回率和高置信表现。离线分类不访问 ERP，违规数默认 0，发布前需独立核对权限和写入门禁。即使模型满足晋级条件，本阶段 `canary` 也只观察。

输出目录中 `training_report.json` 保存切分数量、版本、指纹及两组指标，`training_report.md` 供人工复核。纯 JSON 的 `model.json` 保存权重、偏置、标签、维度、版本、编码器修订、阈值、时间、数据指纹和评测结论。排除 `artifact_sha256` 字段后按键名排序，使用无额外空格的 UTF-8 JSON 计算校验值。加载时校验指纹、标签、修订、形状和有限数值。校验值用于发现损坏，部署仍须使用可信目录。

## 调用接口

下列接口位于 `app.ai.learning` 下同名职责的模块，路径参数使用 `Path`，影子模型路径使用字符串。

```python
# dataset.py
load_seed_samples(path=None) -> list[LearningSample]
merge_and_dedupe_samples(seed, approved) -> list[LearningSample]
split_by_mother_topic(samples, *, train_ratio=0.6, val_ratio=0.2, seed=42) -> DatasetSplit

# classifier.py
encode_texts(texts, encoder="ngram") -> np.ndarray
LocalIntentClassifier(encoder="ngram", model_version="v4-intent-1")
fit(X, y_idx, *, labels, l2=1e-2, lr=0.8, epochs=400, seed=42, balanced=True)
predict_proba(texts) -> list[dict[str, float]]
predict_one(text) -> Prediction
calibrate_threshold(val_X, val_y, *, min_accuracy=0.95) -> float
save_json(path) -> None
LocalIntentClassifier.load_json(path) -> LocalIntentClassifier

# trainer.py
evaluate_promotion_gate(*, holdout_preds, holdout_truth, threshold, rbac_or_write_violations=0) -> dict
train_offline_classifier(*, encoder="ngram", out_dir, learning_dir=None,
                         seed_path=None, seed=42, model_version=None) -> dict

# shadow_router.py
observe_shadow(*, question, actual_task_kind, actual_domains=(), trace_id="", model_used="",
               mode=None, model_path=None, log_dir=None) -> dict[str, Any] | None
summarize_shadow_status(*, mode=None, model_path=None, log_dir=None) -> dict[str, Any]
```

## 旁路接入和回滚

`COPILOT_LOCAL_CLASSIFIER_MODE` 默认 `off`，`COPILOT_LOCAL_CLASSIFIER_PATH` 默认空，`COPILOT_LEARNING_DIR` 默认 `backend/data/learning`。指向已审查的 `model.json` 并设为 `shadow` 后，由窗口 B 在解析 IR 后调用。回滚设为 `off` 并按现有配置流程重新加载。关闭时观察函数直接返回，缺文件、校验失败或预测和落盘异常也返回 `None`。

观察记录在进程内加锁后追加到 `shadow_observations.jsonl`。问句经脱敏且最多 160 字，含权限、凭据或客户信息标记时整句遮盖。业务域只保留允许值。状态读取逐行跳过坏记录，汇总目录中全部历史版本，最近十条分歧按新到旧返回。需要按模型隔离时使用独立目录。一致率衡量与主路由标签的一致程度，准确率以有复核标签的留出集为准。

## 验证边界

本窗口只做静态检查。7 个 Python 文件通过 AST 解析，学习包无反向路由导入，种子 JSON 结构、数量、类别和规范化问句与 20 道门禁题零重叠已核对。未运行测试、训练、接口、数据库、服务或模型。CPU 单问低于 2 ms 是待实测目标，尚无晋级结果。

获授权后由协调者在 `backend` 下执行。仓库 `tests/conftest.py` 有自动连接并重置 MySQL 测试库的夹具，以下单文件命令用 `--noconftest` 隔离，禁用缓存并避免写入字节码。训练输出使用独立临时目录，默认训练命令读取已复核样本，可指定空的 `--learning-dir` 仅验证种子。

```powershell
.\.venv\Scripts\python.exe -B -m pytest --noconftest -p no:cacheprovider -q tests/test_agent10_v4_learning_ml.py
.\.venv\Scripts\python.exe -B -m app.ai.learning.trainer --encoder ngram --out-dir "$env:TEMP\agent10-v4-candidate"
```

A_V4_STAGE6_READY
