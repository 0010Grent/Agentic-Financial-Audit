# 财报排雷 · 追溯利润与现金流的背离

合成公司 A 赚了 **1,000 万元**，经营现金流却是 **−300 万元**。附注提到年末赊销，能解释全部差额吗？

[观看演示](https://0010grent.github.io/Agentic-Financial-Audit/) · [运行示例](#运行示例) · [证据链](docs/case-study.md) · [测试与局限](docs/evaluation.md)

https://github.com/user-attachments/assets/6a60b54d-37eb-4966-a059-d60d3d9f8d44

[独立播放页](https://0010grent.github.io/Agentic-Financial-Audit/) · [MP4 原片](https://0010grent.github.io/Agentic-Financial-Audit/assets/demo.mp4) · 60 秒无声演示，使用离线规则

## 同一笔利润，三种证据状态

**净现比始终为 −0.30。** 程序只让当时可见的证据进入解释。截止日从 4 月 10 日提前一天，报告就不再引用这份附注。

[![核验台显示利润表和现金流量表第 3 行、净现比计算、应收账款附注 N1 和期后回款核查项](docs/assets/evidence.png)](docs/assets/evidence.png)

| 截至 2025 年 4 月 30 日 | D-01b | 现有证据支持什么 |
| --- | --- | --- |
| A　只有三表 | 命中 | 利润为正、经营现金流为负。原因待核实 |
| B　补充 4 月 10 日披露的附注 | 命中 | 赊销可能推迟回款。还要查期后到账记录 |
| C　同一份附注改为 5 月 10 日披露 | 命中 | 截止日看不到这份附注。原因待核实 |

应收账款增加了 400 万元，利润和现金流相差 1,300 万元。仅凭两个期末余额，无法知道本年赊销有多少已收回。[逐行核对金额和反例 D](docs/case-study.md)

## 程序和模型各做什么

```mermaid
flowchart TD
    A[主体、报告期、信息截止日] --> B[程序筛选年报并记录行列]
    B --> C[计算净现比并判断规则]
    C -->|命中 D-01b| D[筛选已披露的相关附注]
    C -->|未命中或无法计算| E[标明结果或缺失原因]
    D --> F[默认规则解释]
    D -->|显式启用| G[本地模型选择假设和备选解释]
    G -->|调用失败或超时| F
    G --> H[核对字段、引用编号及原句]
    F --> H
    H -->|模型输出不合格| F
    H -->|通过| I[程序填入原值并输出报告]
    E --> I
```

模型只能在限定选项里选择，无法改写报表数字。引用即使存在，也要能支持对应判断。例如，把“尚未收回”改成“已收回”，原来的假设就不能继续引用这句附注。当前校验只识别约定的模拟原句。

## 运行示例

下载并解压仓库，进入含 `pyproject.toml` 的目录。使用 **Python 3.13**。在 macOS 或 Linux 上可直接离线运行，无需密钥、模型或第三方运行库。

```bash
export PYTHONPATH=src
python3.13 -m financial_audit --case A
python3.13 -m financial_audit --case B --output report-B.json
python3.13 -m financial_audit --case B --as-of 2025-04-09
python3.13 -m unittest discover -s tests -v
```

A 的 JSON 中 `ratio` 为 `"-0.30"`，`rules.D-01b` 为 `true`，`note` 为 `null`。B 的 `report.citation` 为 `"N1"`，提前截止日后又变为 `null`。导出文件已存在时请选择新文件名。

运行 `python3.13 -m financial_audit --serve`，打开 [本机核验台](http://127.0.0.1:8765/)。选合成公司 A，点击“运行核验”，再点金额或规则编号查看明细。用 Ctrl+C 停止服务。

<details>
<summary>安装到虚拟环境</summary>

在仓库根目录另开终端运行。安装时 pip 可能需要下载构建工具。样例文件保留在仓库中。

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -m financial_audit --case D
```

</details>

<details>
<summary>可选的本地模型对照</summary>

在上述虚拟环境中安装可选依赖。首次下载权重约 1 GB，需联网。推理只读取指定的本地目录，样例数据不外发。

```bash
.venv/bin/python -m pip install '.[model]'
.venv/bin/hf download Qwen/Qwen2.5-0.5B-Instruct --revision 7ae557604adf67be50417f59c2c2f167def9a775 --local-dir ../qwen-audit
.venv/bin/python -m financial_audit --case B --model ../qwen-audit
```

检查 `report.mode` 和 `report.fallback`。默认超时 60 秒。权重缺失、执行失败或输出未通过校验时，报告标明原因并使用规则。网页只运行规则。

</details>

## 验证范围

| 合成样例测试 | 模型解释核验 | 历史规则评测 |
| --- | --- | --- |
| 4/4 对照符合手算预期，33/33 项自动测试通过 | 3/3 次本地推理通过校验，未发生降级。A 与 C 的推理输入相同 | 缺少逐例结果和评测脚本，未复现 |

模型选出的另一种解释是集中支付供应商货款，仍需付款明细验证。提问和阈值用同一批样例调过。[查看失败例、分母和限制](docs/evaluation.md)

## 代码与范围

从团队项目中提取的财报风险筛查模块。个人工作涵盖业务规则、财务取数、证据核对及模块集成。这里用独立代码重建利润与经营现金流的核验流程，保留 D-01、D-01b 和 D-03，未迁移整套评分系统。

- [取数与披露日期](src/financial_audit/sources.py) · [指标、规则与报告](src/financial_audit/audit.py) · [本地模型与校验](src/financial_audit/model.py)
- [命令行](src/financial_audit/__main__.py) · [核验台](src/financial_audit/web.py) · [合成数据](examples/synthetic/) · [测试](tests/)

本例仅展示异常筛查，不能据此认定造假。代码、图文和视频为本版重新制作，未附团队原件、真实财报或模型权重。未授予开源许可。第三方依赖及模型适用各自许可。
