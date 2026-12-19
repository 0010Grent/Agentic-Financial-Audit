"""仅对合成的 D-01b 案例做本地、封闭选项推理。"""

from pathlib import Path

_SUPPORTED = {"id": "N1", "quote": "年末大额赊销，部分货款尚未收回。"}
_FIELDS = {"claim", "citation", "alternative", "missing", "check"}


def validate(payload: dict, decision: dict) -> dict:
    """拒绝未经证实的断言、漏引和任何额外字段，数字始终来自计算层。"""
    if not isinstance(decision, dict) or set(decision) != _FIELDS:
        raise ValueError("解释字段不符，禁止新增数字或结论")
    if payload.get("rule") != "D-01b":
        raise ValueError("仅支持 D-01b")
    if decision["alternative"] not in ("inventory", "supplier_payment"):
        raise ValueError("未知的备选解释")
    if decision["missing"] != "receipts" or decision["check"] != "subsequent_receipts":
        raise ValueError("缺失材料与核查动作不匹配")

    # 合成夹具只有这一句可支持赊销假设。否定句或近似文字都不能通过。
    if decision["claim"] == "credit_sales":
        if decision["citation"] != "N1":
            raise ValueError("赊销假设的引用编号错误")
        if payload.get("evidence") != _SUPPORTED:
            raise ValueError("引用原文不足以支持赊销假设")
    elif decision["claim"] == "unknown":
        if decision["citation"] is not None:
            raise ValueError("未知原因不能附带归因引用")
        if payload.get("evidence") == _SUPPORTED:
            raise ValueError("遗漏了可支持赊销假设的附注")
    else:
        raise ValueError("结论超出允许范围")
    return decision


def infer(payload: dict, model_path: str) -> dict:
    """使用本地 Qwen2.5 指令模型的首词分数做两次二选一。返回值须经 validate。"""
    if not model_path or not Path(model_path).is_dir():
        raise ValueError("模型目录不可用")
    if payload.get("rule") != "D-01b":
        raise ValueError("仅支持 D-01b")

    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    directory = str(Path(model_path).resolve())
    options = dict(local_files_only=True, trust_remote_code=False)
    tokenizer = AutoTokenizer.from_pretrained(directory, **options)
    model = AutoModelForCausalLM.from_pretrained(
        directory, **options, use_safetensors=True, dtype=torch.float32
    ).eval()
    note = payload["evidence"]
    quote = note["quote"] if note else "未取得附注"
    context = f"附注：{quote}\n规则 D-01b，净现比 {payload['ratio']}。\n"

    def score_gap(question: str, choices: tuple[str, str]) -> float:
        tokens = [
            tokenizer.encode(label, add_special_tokens=False) for label in choices
        ]
        if any(len(ids) != 1 for ids in tokens) or tokens[0] == tokens[1]:
            raise ValueError("模型分词不支持单词元选项")
        inputs = tokenizer.apply_chat_template(
            [{"role": "user", "content": context + question}],
            add_generation_prompt=True,
            return_tensors="pt",
            return_dict=True,
        )
        with torch.inference_mode():
            logits = model(**inputs, use_cache=False, logits_to_keep=1).logits[0, -1]
            scores = logits[[ids[0] for ids in tokens]]
            if not torch.isfinite(scores).all():
                raise ValueError("模型分数无效")
            return float(scores[0] - scores[1])

    # 开发案例上选定的保守差值，非概率或已校准的风险阈值。
    supported = (
        score_gap(
            "仅凭上述材料，判断以下陈述是否成立：公司年末有大额赊销，且仍有未收回款项。回答支持或未知。",
            ("支持", "未知"),
        )
        > 1.0
    )
    inventory = (
        score_gap(
            "选一种还需核实的其他现金流出原因。只回答 A 或 B。\nA. 采购存货占用现金\nB. 集中支付供应商货款",
            ("A", "B"),
        )
        > 0
    )
    # 证据编号、材料缺口与核查行动由程序映射。备选解释仅作核查提示。
    return {
        "claim": "credit_sales" if supported else "unknown",
        "citation": note["id"] if supported and note else None,
        "alternative": "inventory" if inventory else "supplier_payment",
        "missing": "receipts",
        "check": "subsequent_receipts",
    }
