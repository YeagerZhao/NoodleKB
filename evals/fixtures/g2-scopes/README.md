# 检索范围与权限样例

这里是本项目原创的两份虚构 Markdown，按仓库许可公开：A 目录保存检查记录，B 目录保存颜色记录。两份都提到同一座桥，只有 B 给出问题需要的颜色；因此“找到相关资料”和“找到完整依据”可以分开验证。

## 要验证什么

先把两份资料完整接入、记录实际文件/修订/视图，再验证五种情况：

1. 本人查全库：命中 B，按固定身份回读一致。
2. 本人限定 A 目录：不交付 B 的答案，记录当前范围缺证。
3. 客户端只获 A 授权：即使知道 B 的编号，也不能读取。
4. 客户端再获 B 指定版本授权：可以检索并固定回读 B。
5. 撤销 B 授权：搜索不再交付 B，旧回读参数也被拒绝。

这些用例只用本地词法、真实认证和隔离测试库，外发调用数为0，不计入新盲题。测试入口是 [test_eval_scopes.py](../../../backend/tests/test_eval_scopes.py)。

## scoped-v2 怎样声明

数据集设置 `schema: scoped-v2`、`scope_file` 和 `scope_sha256`，同时保留原有冻结运行清单和题目指纹。scope 文件位于数据集目录内，包含 `scopes` 数组，每项只有 `scope_id`、`client_id`、`prefix`、`grants`。

本人使用 null client_id 和空 grants。prefix 为 null 表示全库，否则必须是实际目录，不能填写答案文件路径。客户端 grants 逐项固定 `file_id`、`revision_id`、`view_id`，并与数据库的真实授权核对。

每题字段固定为 `id`、`split`、`category`、`question`、`answerable`、`necessary_fact_groups`、`scope_id`、`expected_eligible_source_ids`。后者只审计实际范围，不传给搜索过滤；题内不能另写 token、actor 或 prefix。必要事实组保留全部原件依据，不因无权读取而删掉。

凭证只从本地运行环境取得：`NOODLE_EVAL_OWNER_KEY` 和 `NOODLE_EVAL_CLIENT_TOKENS`（以客户端ID为键的JSON）。清单和公开文件不含真实凭证。认证、存储或回读失败属于评测失败，不能计作正确缺证。
