# Audit B 身份与模型调用台账

2026-12-16，work/liupeiyang，8606bc8 + 三轮集成。开工树 e45e4d723b2985b6d540bf22995112003d18caee，副本 .git/hashes 记录各文件对象。仅 B 增量，不改变业务公式及专业图。建议 A、B、C 顺序在相同快照合入，再复跑跨站反例和并行计量。回退先停正式入口，再在匹配版本 git apply -R；保留独立账本，不回退业务数据。

## 身份与部署

- 本地 APP_ENV=demo、DEMO_MODE=true，限 SQLite 或 demo 目标，保留原演示身份与切换。仅绑定回环，不将演示站暴露给其他用户。测试模式允许项目测试库。配置矛盾不回退管理员。
- 正式 APP_ENV=production、DEMO_MODE=false、DATABASE_TARGET=configured，配置独立 IDENTITY_SECRET（至少 32 随机字节），未配置 503。仅由受信任的同源身份网关注入 Authorization: Bearer uid.role.expiry.signature。网关先清除客户端身份头，独立验证企业会话和请求来源；签名为 HMAC-SHA256 十六进制，消息为 `erp:production:uid.role.expiry`，expiry 为 Unix 秒，最长 1 小时。账号和角色逐次读取，停用、撤角、过期拒绝。未提供签发、单点登录或单会话撤销服务。受信网关和 TLS 是交付前提。定时 11 用 BRIEF_USER 的员工 ID，12 保留既有巡检身份，均不使用浏览器身份。
- 演示原例外：采购可看 08、运营 05 可用库存、老板 12 可试算。正式在原工具权限之外检查场景授权。业务签字后可按需设 CROSS_DOMAIN 为 JSON 数组，例如 `["buyer:profit_attribution:finance","operator:ad_diagnosis:inventory","approver:smart_replenishment:procurement"]`。不解除成本、金额、店仓和审批限制。10、11 多域合查默认从严。新正式追踪保存占位摘要，旧记录不删除，正式模式不能靠历史还原原文。

## 通道与费用

默认 MODEL_CHANNEL=off。套餐地址禁止；未复用旧密钥。正式应用配置仅示例：MODEL_CHANNEL=bailian，LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1，BACKEND_MODEL_KEY 由部署方单独注入，需先核实服务协议、地区、模型版本及预算。参考 https://help.aliyun.com/zh/model-studio/token-plan-faq 和 https://help.aliyun.com/zh/model-studio/model-pricing ，本轮未在线复核条款。模拟只接受演示或测试下 MODEL_CHANNEL=mock 和 http://127.0.0.1:端口/v1。MODEL_BUDGET_CALLS 默认每请求 24 次尝试，非账户金额上限。

MODEL_PRICES 示例（仅用于模拟，单位每百万 token，不是供应商报价）：

```json
[{"service":"mock","region":"beijing","model":"qwen-plus","version":"fixture","currency":"CNY","start":"2026-01-01","end":"2027-01-01","min":0,"max":100,"input":"1.25","output":"3","cached":"0.5"}]
```

日期 UTC 和输入量阶梯均左闭右开。11 输入含 2 缓存，输出 3，(9×1.25+2×0.5+3×3)/1000000=0.00002125。缺用量、价格不唯一或缺缓存而费率不同，不核价。只算参考费用；未接实际账单。独立 USAGE_PATH 默认 backend/data/usage-环境.db，首次建 SQLite usage_v1，不向 MySQL 或 SQLite 业务库加表。部署按环境隔离文件、限制服务账号访问并备份。

管理员 AI 工作台 → 模型用量与参考费用。GET /api/ai/usage 可选 day、agent、model；trace 查询明细。step 0 是请求结果，正数为模型尝试，重试算一次额外尝试。分组请求数不能跨组相加。场景响应新增 model_audit，registry 改返 model_status。模型返回可用与业务采纳分开，采纳按最终标签推断，不替代图内工具校验。

## 验收与边界

第二轮全量 871 通过、22 跳过、0 失败。全量启动后追加正式 HTTP 测试及路由、追踪收紧；最终专项和数据库启动共 8 项因等待测试锁超时未执行，锁释放后按原机制重跑 8 项全过（含 12 场景无身份 401），不叠加计数。最终前端构建通过。

- 副本 backend 运行 `uv run --extra dev --extra milvus pytest -v`，仅专用测试 URL 和项目锁，MODEL_CHANNEL=off，RAG_BACKEND=local，Redis、外部密钥与定时关闭。首轮 791 过、80 失败、22 跳过；修复离线替身选择、追踪号格式和重置兼容，密集回归仅进程 AI_RATE_LIMIT_PER_MINUTE=2000。专项 `tests/test_audit_governance_boundary.py`。
- 复制审查 offline.py 到副本 .git/qa，从 backend 以 .venv/Scripts/python ../.git/qa/offline.py 执行，九岗×十二场景及无身份演示、12 次越店均已跑，越店均 403。53 张表指纹不变，分析、审计及独立归档另计。原空白响应曾为 local 加 qwen 标签；本地 HTTP 503、成功、空白三次尝试，重试一次，空白降级。未发起外部模型调用。
- frontend `pnpm.cmd run build`。Edge 1440、390，VITE_API_TARGET 指向 8142，5242 代理聊天与后台 trace 匹配，管理员表格、模拟 503 重试恢复、仓库岗切换与 403，页面横向溢出均 0。
- 不作为生产放行依据。当前计量覆盖同步 ChatOpenAI，未覆盖嵌入、异步流式、全部图内语义拒绝；独立线程未传播 ContextVar 时归 unattributed，C 集成须显式传递 copy_context 并核对。大规模账本需分页、汇总与保留策略。企业身份、外部模型、真实价格账单、全部业务工具输入脱敏、正式岗位例外及导出仍需联合验收。
