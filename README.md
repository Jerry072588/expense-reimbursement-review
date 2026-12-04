# 费用报销审核 Skill

根据公司费用报销制度，逐行核对报销单、票据和相关业务事实，出具供人工复核的报告。规则随公司和期间提供。风险线索、明确差异和待补资料分别呈现。

## 用 Agent 审核

在 Agent 里打开完整仓库，然后请它按[费用报销审核 Skill](.agents/skills/expense-reimbursement-review/SKILL.md)工作。首次审核某家公司，先提供适用的费用报销制度及补充条款。Agent 从制度中整理规则，再从单据和附件中取证。已确认且适用的规则包可以复用。

## 在本地试跑

推荐 Python 3.11 或以上。本地审核使用标准库，无需 API 密钥。请从仓库根目录执行：

```text
python -B -X utf8 -m tools.reimbursement_review --claim examples/claim.json --rules examples/rules.json
python -B -X utf8 -m unittest discover -s tests -q
```

样例使用虚构公司、单据和制度。审核命令默认将报告输出到终端；也可通过 `--report` 与 `--audit-json` 分别保存人读报告和检查依据。输入示例、累计范围、付款凭证、日期及查验状态见[审核契约](skills/expense_reimbursement_review.md)。

实际使用时，把公司制度、报销单、凭证与报告放在使用方指定的受控目录。本工具处理已取得的资料，由人工决定审批。

## 许可证

本仓库采用 [MIT 许可证](LICENSE)。
