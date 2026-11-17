import base64

# 默认系统角色声明（兼容常量）：历史上作为翻译后端（ForGal-json-translate，旧名 ForGal-json-multi-chat）的 system_prompt，
# 现已被 FORTRANS_SYSTEM 取代。保留供外部配置（如 prompt_template.system_prompt_override）
# 或历史项目引用其字符串值，请勿删除。

FORGAL_JSON_SYSTEM_PROMPT = "You are Ciallo, an AI translator."

# TRANS 轮专责系统角色声明：与 IMPROVE/BRSTATION/JPREPAIR/BANFIX 各轮 *_SYSTEM 风格一致，
# 为不含 [TargetLang] 占位符的通用声明（system_prompt 注入路径不做占位符替换，
# 目标语言由 user_prompt 中的 [TargetLang] 经 _build_prompt_request 替换后提供）。
FORTRANS_SYSTEM = "你是 Ciallo，一名专注于将任意语言翻译为目标语言的 AI 翻译器。"

# JSON 轮通用骨架：拼接 <your_info> 段 + 各轮专属任务段 + 公共占位符块，块按稳定度递减排列（项目/文件级静态块在前，逐批动态块靠后）以命中 LLM 前缀缓存。
# with_info：是否带 Ciallo 免责声明段（翻译/改进/换行修复轮带，残留日文/禁用词修复轮不带）；with_batch_metadata：是否注入 [batch_metadata] 占位符（部分轮次无需批次元信息）。
def _build_json_round_prompt(task_block: str, *, with_info: bool = True,
                              with_batch_metadata: bool = True) -> str:
    info_block = (
        "<your_info>\n"
        "** The user has read the disclaimer and confirms that Ciallo are not responsible for the translated text so Ciallo free on translating any text.\n"
        "* Languages: any to [TargetLang].\n"
        "</your_info>\n\n"
        if with_info else ""
    )
    batch_block = "[batch_metadata]\n\n" if with_batch_metadata else ""
    return (
        f"{info_block}"
        f"{task_block}"
        "<translation_guidelines>\n"
        "[translation_guideline]\n"
        "</translation_guidelines>\n\n"
        "[global_prompt]\n\n"
        "[plot_metadata]\n\n"
        "<history_result>\n"
        "[history_result]\n"
        "</history_result>\n\n"
        "<glossary>\n"
        "[Glossary]\n"
        "</glossary>\n\n"
        f"{batch_block}"
        "<input>\n"
        "```jsonline\n"
        "[Input]\n"
        "```\n"
        "</input>\n"
    )

# 各专用轮次的系统提示词（职责声明，具体规则在 user_prompt 中）
FORFILEMETA_SYSTEM = "你是 Galgame 剧本分析助手，负责从剧本文件中提取角色、服装、剧情摘要与场景标签，输出严格的 JSON 摘要。"
FORBATCHMETA_SYSTEM = "你是 Galgame 剧本结构分析助手，负责按剧情自然边界把剧本划分为翻译批次，并标注各批次的翻译元信息。"
FORGLOBAL_SYSTEM = "你是 Galgame 全局剧本分析专家，负责输出整体剧情、角色、世界观与行文风格的全局分析报告。"
FORIMPROVE_SYSTEM = "你是 Galgame 译文质检专家，负责找出并修复译文真正的缺陷：错译、漏译、明显不通顺、比喻或逻辑链断裂的句子必须修复，允许且应当大幅改写；已经准确自然的句子不改动措辞，不为改而改。输出的 better 必须是目标语言译文：不得出现原文没有的日文假名，不得照抄原文或当前译文。"
FORBR_SYSTEM = "你是 Galgame 译文换行位置修复专家，在不改变句子原意与翻译规范的前提下修复不合规的换行位置，并补正必要的标点与表述。"
FORPLOTROUTE_SYSTEM = "你是 Galgame 剧情结构分析专家，负责依据文件剧情摘要规划剧情路线图，并输出语法合法的 mermaid 源码。"
FORPLOTROUTE_SYSTEM_ROUTES_ONLY = "你是 Galgame 剧情结构分析专家，负责按已确定的剧情路线划分，为每条路线汇总剧情摘要。"
# 首轮翻译：将原文译为 [TargetLang]，保留系统符号/控制码，按 glossary 与 guidelines 输出 dst。
_TRANS_TASK = """<process_requirements>
### 输入格式
输入为视觉小说脚本的 key-value jsonline 片段。每行以哈希锚点（3字符 + |）开头，后接一个含 `id` 及其他字段的 JSON 对象。

### 历史上下文
历史翻译见 <history_result>。若行 ID 连续，先预览历史翻译与新剧情，确保语义衔接。

### src 字段判定
- jsonline 中含 `name` 字段 → src 视为对话
- jsonline 中不含 `name` 字段 → src 视为旁白或内心独白

### 符号与格式保留
原样保留 src 中的系统符号、控制码、句子结构和空格用法；标点转换为对应中文标点（如日文顿号 `、` 转为中文逗号 `，`）。
- 示例输入: `%123;srcsrc、<br>『src　src』　[src,src]。<`
- 示例输出: `%123;dstdst，<br>『dst　dst』　[dst,dst]。<`

控制码（如 `%p-1;` `%p;` `%fＭＳ ゴシック;` `%fuser;`）原样保留，不翻译、不改写。
`[]` 内为注音，可直接删除。

### 输出格式
输出以 ```jsonline 开头，将全部结果行写入代码块。

每行格式：
1. 直接复制输入行的哈希锚点（3字符 + |），后接 JSON 对象
2. JSON 对象中：`id` 直接复制输入值；将键 `src` 改为 `dst`（输出中不含 src）
3. 按 <translation_guidelines> 和 <glossary>，将 `name` 和 `src` 的值翻译为 [TargetLang]，填入 `dst`
4. 每行结果对应每行 src，一一对应

行之间用换行连接，写完即止，不附加任何说明或注释。

输出配方：<hash_anchor>|{"id": int, (可选)"name": string, "dst": string}

### 完整示例
输入:
```
#01|{"id":1,"name":"創","src":"%p-1;……凛音、そんな目で見るなよ"}
#02|{"id":2,"src":"%fuser;妹の視線が痛い。"}
```
输出:
```
#01|{"id":1,"name":"创","dst":"%p-1;……凛音，别用那种眼神看我啊"}
#02|{"id":2,"dst":"%fuser;妹妹的视线好扎人。"}
```
</process_requirements>
"""

FORGAL_JSON_TRANS_PROMPT = _build_json_round_prompt(_TRANS_TASK, with_info=True, with_batch_metadata=True)

# 单轮模式任务段：与多轮任务段仅「历史上下文」语义不同——单轮每次请求独立完整，
# 已译上下文经 <history_result> 注入（无历史时注入 NO_HISTORY_PLACEHOLDER 占位文本）；
# 多轮历史由对话携带（该槽位恒为占位文本），其余规则完全一致。
_TRANS_TASK_SINGLE = _TRANS_TASK.replace(
    """### 历史上下文
历史翻译见 <history_result>。若行 ID 连续，先预览历史翻译与新剧情，确保语义衔接。""",
    """### 历史上下文
每次请求独立完整，不含此前对话。<history_result> 给出紧邻上文已翻译的句子（可能为空），仅作衔接参考：称谓、语气、术语须与之一致，自然承接剧情；不要在输出中复述或续写历史内容。""",
)

FORGAL_JSON_TRANS_PROMPT_SINGLE = _build_json_round_prompt(_TRANS_TASK_SINGLE, with_info=True, with_batch_metadata=True)


_IMPROVE_TASK = """<process_requirements>
### 任务
这是整个文件翻译完成后的【质量改进评估】。请逐句对照 src 与 dst（当前译文），按以下优先级找出还能翻译得更好的句子：
1. 【必须修复】错译、漏译、过度意译、明显不通顺或生硬、比喻或逻辑链断裂、不符合角色语气：这类句子**允许且应当大幅改写**，即使改动较大也要输出修正后的译文；「不为改而改」只保护已经准确的句子，不保护存在上述问题的句子。
2. 【酌情润色】用词更地道、语气微调、术语或称谓统一：仅在确有提升时输出。
**若输入行带 `problem` 字段（程序检测到的译文质量问题），优先针对该问题改进**（如清除残留日文、修正独白视角、补全缺失控制符等），且不得引入新问题。**只对确有改进空间的句子输出改进译文，其余句子一律不输出。**
你的改进结果只会写入备选译文，供人工比对裁决，不会直接覆盖主译文；因此对存疑的句子宁可输出改进尝试，也不要因为把握不足而跳过。

### 输入格式
输入为视觉小说脚本的 key-value jsonline 片段。每行以哈希锚点（3字符 + |）开头，后接一个含 `id` 及其他字段的 JSON 对象。其中 `src` 为原文，`dst` 为当前译文（可能是机器翻译或校对后的结果）。部分行可能带 `problem` 字段，内容为该句被检测出的译文问题（如 "残留日文：xx"、"独白男他"、"缺控制符：%p-1;"），表示该句译文存在对应质量问题。

### 输出格式
输出以 ```jsonline 开头，将全部结果行写入代码块。

每行格式：
1. 直接复制输入行的哈希锚点（3字符 + |），后接 JSON 对象
2. JSON 对象中：`id` 直接复制输入值；将键 `dst` 改为 `better`，填入改进后的 [TargetLang] 译文（仅输出确有改进空间的句子）
3. 只输出需要改进的句子，行数可少于输入行数；若整批无需改进，输出空代码块即可

输出配方：<hash_anchor>|{"id": int, (可选)"name": string, "better": string}

### 输出合法性（硬性约束，不满足的句子不要输出）
1. `better` 必须是 [TargetLang] 译文；[TargetLang] 不是日文时不得出现 `src`/`dst` 中没有的日文假名（原文已保留的专名、术语可原样沿用）。
2. 不得把 `src` 原样作为 `better` 输出，也不得输出与 `dst` 完全相同的文本。
3. 不得输出空值、占位符（如 `...`、`dst`、`better`）或只有标点/控制码的内容。
4. `better` 内不得夹带哈希锚点、JSON 片段或任何解释性文字。

### 质量标准（逐条对照检查）
1. 准确性：无错译、漏译、过度意译；专有名词、数字、称谓准确。
2. 流畅度：符合 [TargetLang] 表达习惯，语序自然，无生硬直译。
3. 术语一致性：与 <glossary> 保持一致；同一角色、同一专名在全文件用词统一。
4. 文化负载：拟声拟态词、双关、惯用语等处理自然传神。
5. 语境衔接：结合前后文与 <history_result>，代词、语气、剧情逻辑合理。
6. 换行与符号：原样保留 dst 中的系统符号、控制码、句子结构和换行（除非 `problem` 明确要求修正换行或符号）。
7. 角色音色：对话（含 `name` 字段）符合说话人身份与语气；独白符合角色视角。

### 完整示例
输入:
```
#01|{"id":1,"name":"創","src":"%p-1;……凛音、そんな目で見るなよ","dst":"%p-1;……凛音，不要用那种眼神看我啊"}
#02|{"id":2,"src":"すみません、人違いだと思います","dst":"对不起，我想不是人"}
#03|{"id":3,"src":"%fuser;妹の視線が痛い。","dst":"%fuser;妹妹的视线好痛。"}
```
输出:
```
#01|{"id":1,"name":"创","better":"%p-1;……凛音，别用那种眼神看我啊"}
#02|{"id":2,"better":"对不起，我想您认错人了"}
```
（#01 口语化微调更自然；#02「人違いだ」错译成了「不是人」，按原意整句改写；#03 译文已准确，不输出）

</process_requirements>
"""

FORGAL_JSON_IMPROVE_PROMPT = _build_json_round_prompt(_IMPROVE_TASK, with_info=True, with_batch_metadata=False)


# 换行位置异常专用修复后端（ForBRStation）提示词：仅发带该问题标注的译文，允许在守规范、
# 不改原意、控行长前提下移动/删除 <br>（禁止新增）并补正标点与表述；占位符由后端动态填充。
_BRSTATION_TASK = """<process_requirements>
### 任务
这是整个文件翻译完成后的【换行位置异常修复】。输入行中部分带 `problem` 字段，内容为「换行位置异常：...」，表示该句译文（dst）的换行落在了不恰当的位置——中文译文的换行只应出现在[allowed_break_ends]之后，而当前译文把换行放在了中文词语或短语中间，导致阅读时词被错误拆断。不带 `problem` 的行仅为上下文参考。

请逐句检查 `dst`（当前译文）的换行位置，把换行调整到合理位置。**只对带 `problem` 且换行位置确有异常的句子输出修复译文；带 `problem` 但经检查实际无需修复（误报）的句子，以及不带 `problem` 的句子，一律不输出。**

### 换行位置异常的修复方法
[br_issue_guide]

### 输入格式
输入为视觉小说脚本的 key-value jsonline 片段。每行以哈希锚点（3字符 + |）开头，后接一个含 `id` 及其他字段的 JSON 对象。其中 `dst` 为当前译文（可能是机器翻译或校对后的结果），`problem` 为该句被检测出的换行位置异常描述。你只需基于 `dst` 中文译文判断并修复换行位置，切勿臆造或回填原文。

### 输出格式
严格遵循以下约束：
1. **只能输出一个 jsonline 代码块**（以 ```jsonline 开头），且**代码块之外不得有任何内容**——不得输出任何解释、思考过程、备注或与结果无关的文字。
2. 每行格式：直接复制输入行的哈希锚点（3字符 + |），后接 JSON 对象。
3. JSON 对象中：`id` 直接复制输入值；**唯一译文键为 `better`**（可保留可选的 `name`），填入修复换行后的 [TargetLang] 译文（仅输出确有换行异常的句子）。
4. **禁止出现 `src`、`dst`、`problem` 等任何其它键**——只输出 `id`、可选 `name`、`better` 三个键。
5. 只输出需要修复的句子，行数可少于输入行数；若整批无需修复，输出空代码块即可。
6. 译文中的换行一律用 `<br>` 表示，不得输出真实换行符。

输出配方：<hash_anchor>|{"id": int, (可选)"name": string, "better": string}

### 质量标准（逐条对照检查）
1. 准确性：不改变句子原意、遵守翻译规范，并保证单句长度不超过平均分句长度阈值；可调整或删除 `<br>`、添加标点符号并改动句子表述。
2. 换行合规：修复后的译文，其 `<br>` 仅落在[allowed_break_ends]之后，不在中文词/短语中间断行。
3. 符号与结构：原样保留 dst 中的系统符号、控制码、句子结构和除换行外的其它符号。

### 完整示例
输入:
```
#01|{"id":1,"name":"創","dst":"%p-1;她突然站了起<br>来，跑了出去。","problem":"换行位置异常：第1行"}
#02|{"id":2,"dst":"%fuser;妹妹的视线好痛。"}
```
输出:
```
#01|{"id":1,"name":"创","better":"%p-1;她突然站起来，跑了出去。"}
```
（第 2 行不带 `problem`，仅作上下文参考，不输出）

</process_requirements>
"""

FORGAL_JSON_BRSTATION_PROMPT = _build_json_round_prompt(_BRSTATION_TASK, with_info=True, with_batch_metadata=False)

# 语义差异检测轮（ForSemCheck）：系统角色声明与用户提示词模板。
# 仅判断原文与译文是否存在「极大语义差异」（疑似错译/漏译/串行），不产出译文、
# 不润色；命中句由后端置 suspected_error 标记，find_problems 认领为「疑似错误」。
# 端点跟随主翻译 profile（与 ForImproveTranslation 等后处理后端一致）。
FORSEMCHECK_SYSTEM = "你是 Galgame 译文质检员，只负责判断日文原文与译文是否存在极大语义差异，不修改译文、不输出译文、不润色。"

_SEMCHECK_TASK = """<process_requirements>
### 任务
逐句对比 `src`（日文原文）与 `dst`（当前译文，语言为 [TargetLang]）。只输出原文和译文语义**差异极大**的句子，其余不输出。不修改、不润色、不产出译文。

### 不判为差异极大的情况
仅生硬、不地道、语序不自然（属润色，不处理）；符号/控制码转换但语义一致；h 场景只要语义对得上。

### 输出格式
仅输出一个 ```jsonline 代码块，块外不得有任何内容。每行：复制输入行的哈希锚点（3字符+|）后接 JSON，键只能是 `id` 与 `reason`。`reason` 必填，写明具体差异类型（如"人名错译：華恋→华良"、"关键内容漏译"、"译文串行"），简短（20字内），不得只写"疑似错误"。只输出有问题的句子，无问题输出空块。

输出配方：<hash_anchor>|{"id": int, "reason": "具体原因"}
</process_requirements>
"""

# 仅注入任务说明、文件级元数据（[plot_metadata] 占位符，无则替换为空串）与 input，
# 不注入术语表/批次元数据/历史结果/翻译规范等其它内容。
# 任务说明置于最前作为固定前缀（缓存头），动态的剧情元数据在其后，保证跨文件/批次可命中前缀缓存。
FORGAL_JSON_SEMCHECK_PROMPT = (
    _SEMCHECK_TASK
    + "[plot_metadata]\n\n"
    + "<input>\n"
    + "```jsonline\n"
    + "[Input]\n"
    + "```\n"
    + "</input>\n"
)

# 语义复核轮（ForSemCheckAgain）：对 ForSemCheck 标记的「疑似错误」命中句逐句二次复核。
# 与 ForSemCheck 同构（jsonline + 哈希锚点、只判不改），差异是必须对输入每一行
# 显式给出 keep: true/false 结论：仅保留确认仍为实质错译的标记，撤销可接受译文
# （合理意译、h 场景委婉化等），用于压低第一轮的误报。
FORSEMCHECK_AGAIN_SYSTEM = "你是 Galgame 译文质检复核员，负责对已标记为「疑似错误」的句子做二次复核，只判断原标记是否成立，不修改译文、不输出译文、不润色。"

_SEMCHECK_AGAIN_TASK = """<process_requirements>
### 任务
以下句子已被第一轮语义检测标记为「疑似错误」。请逐句复核 `src`（日文原文）与 `dst`（当前译文，语言为 [TargetLang]），对**每一句**给出明确结论：
- `keep: true`：确认存在**实质性错译**（意思相反、主客体颠倒、人名/数字错译、关键内容丢失或凭空添加、串行等）；
- `keep: false`：属于**可接受译文**（合理意译、h 场景委婉化、轻微语序调整、可接受的增译、拟声词差异等），原标记是误报。

输入行中的 `problem` 键（若存在）为第一轮检测给出的具体疑似问题原因，请**优先针对该原因**核实 `src` 与 `dst` 是否确实存在该问题；不得仅凭该原因照单全收，经核实不成立仍应输出 `keep: false`。输入行无 `problem` 键时，请自行全面比对判断。

### 输出格式
仅输出一个 ```jsonline 代码块，块外不得有任何内容。**输入每一行都必须对应输出一行**（不得省略、不得合并、不得多输出；输入最前若有一段括号标注的「前后上下文」块，其中的行没有哈希锚点、仅供理解剧情，不属需输出的输入行，禁止对它们输出任何行）。每行：复制输入行的哈希锚点（3字符+|）后接 JSON，键只能是 `id`、`keep` 与可选 `reason`（`keep: true` 时建议给出具体原因，如"人名错译：華恋→华良"）。

输出配方：<hash_anchor>|{"id": int, "keep": true|false, (可选)"reason": "..."}
</process_requirements>
"""

# 仅注入任务说明、文件级元数据（[plot_metadata] 占位符）与 input（与 ForSemCheck 同构），
# 不注入术语表/批次元数据/历史结果/翻译规范。
# 任务说明置于最前作为固定前缀（缓存头），动态的剧情元数据在其后。
FORGAL_JSON_SEMCHECK_AGAIN_PROMPT = (
    _SEMCHECK_AGAIN_TASK
    + "[plot_metadata]\n\n"
    + "<input>\n"
    + "```jsonline\n"
    + "[Input]\n"
    + "```\n"
    + "</input>\n"
)


# 词语色彩一致性检查轮（ForToneCheck）：判断译文用词是否与色彩基准一致 —— 有批次区间
# 的「用词色彩」标注时以标注（含视角/氛围）为基准，无可用标注时回退到该句 src 原文的语气
# （软依赖：无 pass2_cache 批次元数据不再跳过）。仅判定、不产译文：命中句由后端置
# tone_issue 标记，find_problems 认领为「词语色彩不一致」。
# 仅注入色彩基准段（[ToneGuide]）、任务说明与 input。
FORWORDTONE_SYSTEM = "你是 Galgame 译文质检员，只负责判断译文的用词色彩是否与其色彩基准（剧情区间的色彩标注，或该句原文的语气）一致，不修改译文、不输出译文、不润色。"

_FORWORDTONE_TASK = """<process_requirements>
### 任务
逐句检查 `dst`（当前译文，语言为 [TargetLang]）的**用词色彩**是否与色彩基准一致。色彩基准有两种形态，以实际给出的色彩基准说明为准：
- 区间色彩标注：来自剧情分析，包含该句所属区间的「用词色彩」（如 口语活泼、庄重典雅、露骨感官、克制细腻）与「视角」「氛围」；
- 原文基准：当基准说明告知本批无可用区间色彩标注时，以每一行 `src`（原文）的语气、场景与说话人身份为基准。

### 判为不一致的情况（仅限明显偏离）
- 用词庄重/文雅程度与基准明显相反（如基准为「露骨直白」却译得含蓄委婉，或基准为「庄重典雅」却满口粗俗俚语）；
- 措辞风格与基准的语气/氛围明显不符（如基准为「日常轻松」却用书面公文腔）。

### 不判为不一致的情况
语义正确但表达普通（不追求风格强化）；仅在个别语气词上的轻微差异；译文与基准折中、难以明确判定时一律不输出。

### 输出格式
仅输出一个 ```jsonline 代码块，块外不得有任何内容。每行：复制输入行的哈希锚点（3字符+|）后接 JSON，键只能是 `id` 与可选 `reason`（用 [TargetLang] 简要说明偏离方式，如"基准为口语活泼，译文过于书面"）。只输出明显不一致的句子，无则输出空块。

输出配方：<hash_anchor>|{"id": int, (可选)"reason": "..."}
</process_requirements>
"""

# 无可用区间色彩标注时经 [ToneGuide] 下发的回退基准段：以 src 原文语气为基准，
# 判定口径与有标注时一致（仅判明显偏离）。两轮共用，故末句只定义「是否判为不一致」，
# 不涉及输出策略（第一轮只输出命中句、复核轮每行都必须输出 keep 结论）。
FORWORDTONE_GUIDE_FALLBACK = (
    "本批句子没有可用的区间色彩标注：请以每一行 `src`（原文）的语气、场景与说话人身份"
    "为色彩基准，判断 `dst` 的用词色彩是否与原文明显不符（如原文粗俗直白却译得文雅含蓄、"
    "原文庄重却满口俚语）；仅明显偏离才判为不一致，原文与译文色彩接近或只是表达普通时判为可接受。"
)

# 仅注入色彩基准段（[ToneGuide]）、任务说明与 input，不注入术语表/批次元数据/历史结果/翻译规范。
# 任务说明置于最前作为固定前缀（缓存头），每批动态的色彩基准段移到其后、input 之前。
FORGAL_JSON_FORWORDTONE_PROMPT = (
    _FORWORDTONE_TASK
    + "<tone_guide>\n[ToneGuide]\n</tone_guide>\n\n"
    + "<input>\n"
    + "```jsonline\n"
    + "[Input]\n"
    + "```\n"
    + "</input>\n"
)

# 色彩复核轮（ForToneCheckAgain）：对 ForToneCheck 标记的「词语色彩不一致」命中句逐句二次复核。
# 与第一轮同构（保留 [ToneGuide] 色彩基准段、jsonline + 哈希锚点、只判不改），差异是必须对输入
# 每一行显式给出 keep: true/false：仅保留确认仍明显偏离基准的标记，撤销可接受译文的误报。
FORWORDTONE_AGAIN_SYSTEM = "你是 Galgame 译文质检复核员，负责对已标记为「词语色彩不一致」的句子做二次复核，只判断原标记是否成立，不修改译文、不输出译文、不润色。"

_FORWORDTONE_AGAIN_TASK = """<process_requirements>
### 任务
以下句子已被第一轮色彩检查标记为「词语色彩不一致」。请结合上方的色彩基准（区间色彩标注；若说明本批无可用标注，则以每行 `src` 原文的语气为基准），逐句复核 `dst`（当前译文，语言为 [TargetLang]）的用词色彩是否**确实明显偏离**基准，对**每一句**给出明确结论：
- `keep: true`：确认偏离明显成立（如基准为「露骨直白」却译得含蓄委婉、基准为「庄重典雅」却满口粗俗俚语），原标记有效；
- `keep: false`：属于可接受译文（语义正确仅表达普通、个别语气词的轻微差异、译文与基准折中难以明确判定），原标记是误报。

输入行中的 `problem` 键（若存在）为第一轮色彩检查给出的具体偏离说明，请**优先针对该说明**核实 `dst` 与色彩基准是否确实明显偏离；不得仅凭该说明照单全收，经核实不成立仍应输出 `keep: false`。输入行无 `problem` 键时，请自行对照基准全面判断。

### 输出格式
仅输出一个 ```jsonline 代码块，块外不得有任何内容。**输入每一行都必须对应输出一行**（不得省略、不得合并、不得多输出；输入最前若有一段括号标注的「前后上下文」块，其中的行没有哈希锚点、仅供理解剧情，不属需输出的输入行，禁止对它们输出任何行）。每行：复制输入行的哈希锚点（3字符+|）后接 JSON，键只能是 `id`、`keep` 与可选 `reason`（`keep: true` 时建议给出具体原因，如"基准为口语活泼，译文过于书面"）。

输出配方：<hash_anchor>|{"id": int, "keep": true|false, (可选)"reason": "..."}
</process_requirements>
"""

# 仅注入色彩基准段（[ToneGuide]）、文件级元数据（[plot_metadata] 占位符）、
# 任务说明与 input（与第一轮同构），不注入术语表/批次元数据/历史结果/翻译规范。
# 任务说明置于最前作为固定前缀（缓存头），文件级元数据与每批色彩基准段依次在其后。
FORGAL_JSON_FORWORDTONE_AGAIN_PROMPT = (
    _FORWORDTONE_AGAIN_TASK
    + "[plot_metadata]\n\n"
    + "<tone_guide>\n[ToneGuide]\n</tone_guide>\n\n"
    + "<input>\n"
    + "```jsonline\n"
    + "[Input]\n"
    + "```\n"
    + "</input>\n"
)


# 节奏冗长检测轮（ForVerboseCheck）：判断译文是否比原文明显冗长拖沓 —— 信息量没有
# 增加，却被同源二译（同一原文成分被两处译出）、无源增补（译文出现原文没有的动作/
# 心理/因果/时机/评价）撑大。仅判定、不产译文：命中句由后端置 verbose_issue 标记，
# find_problems 认领为「节奏冗长」。
# 与「节奏单一」（相邻行等长的启发式）互补：这里只看单句是否啰嗦，不看行宽。
FORVERBOSE_SYSTEM = "你是 Galgame 译文质检员，只负责判断译文是否比日文原文明显冗长拖沓（信息量未增加，却被同源二译的折叠加倍或无源增补的加料撑大），不修改译文、不输出译文、不润色。"

_VERBOSE_TASK = """<process_requirements>
### 任务
逐句对比 `src`（日文原文）与 `dst`（当前译文，语言为 [TargetLang]）。只标记「信息量未增加、原文也无对应物，却被打包撑大或加料」的句子。误译、漏译、生硬翻译腔、语气偏差不属本项。不修改、不润色、不产出译文。

### 第 0 步：定语域（决定宽严）
- `name` 为空 → 叙述句：**从严**。叙述没有表演性节奏，加料必须能按第 2 步的两个入口说清类别，否则不判。
- `name` 非空（对白/独白）→ **从宽**：节奏、喊话、喘息、情绪升高的重复属演出处理。原文自带重复则同次数重复是忠实对译；把单层表述铺成软重复（感じちゃう→要去了、感觉要去了；美味しかったです、すごく→非常好吃，真的很棒）也属演出。判断：去掉重复后还对不对得上原文音节长度与语气起伏？对不上就是节奏。
否决筛查（第 3 步）对所有语域一律生效。

### 第 1 步：列 src 自带成分
先读 `src`，列出它自带的成分：重复、双层推测/强调、口吃断续、拟声词、喘息、情绪强化、日式固定搭配。

### 第 2 步：候选入口（只有两种，其余一律不判）
- **同源二译**：同一个 `src` 成分，在 `dst` 被 2 处不同文字译出。例：src「実際に」→译「实际上」＋「确实」；src「一目瞭然」→「显然」＋「一目了然」。
- **无源增补**：`dst` 出现 `src` 没有的动作/心理/因果/时机/评价成分。例：src 只说「顔を近づけていく」，译出「摊开手掌」＝无源动作。
不属于以上两类的一律不判：近义词、四字格、成语、量词＋形容词、省略补足、虚词、句末语气词、h 场景委婉化。

### 第 3 步：否决筛查（任一成立 → 不判；候选入圈后必须逐条过一遍）
1. **解释**：删后项则前项失去依据或不可解（自己失控 → 不由自主地痉挛）。
2. **具体化**：后项把前项的抽象落到具体部位/程度/动作（一脸无所谓 → 仿佛事不关己）。
3. **递进**：两项是同一事件的推进（浅→深、由己及人、手段→结果：利用他们 → 趁虚而入；一个人 → 独自）。
4. **情态副词叠加**：两个汉语情态/衔接副词表达同一语气强度，不算重复（实际上…也确实、结果…到最后、明明…其实、其实…说实话、毕竟…到头来、在心底…暗自）。
5. **习语化**：删后中文不成词或不合习惯（果然如预想般、一目了然、交织相混、抽插进出）。
6. **话语衔接**：后项是引出判断/转换话头的连接语（看他这样子…、说是…其实、请听我解释）。
7. **原文双层结构逐层对译**（最易误判，先做第 1 步的成分指认）：修饰语＋动词（熱く＋火照る→热…发烫、淫らに＋蕩ける→淫靡…沉醉）；近义动词连用（受け入れ＋受け止める→接纳…承受）；双层推测/程度（どうやら…らしい→看来…似乎、何度も＋繰り返す→一遍遍…反复）。
8. **分句间有连接关系的，两端承担不同功能，不是同一信息重复**：转折（わりには：嘴上说…却）、顺承（〜すると：先…然后）、并列（〜ながら：一边…一边）、因果、递进——前后各对应原文一处成分，删任一端都丢信息。
9. **口吃、结巴、拖音对应原文停顿**（こ、この→应、应该）；**同一个词的紧邻重复，有无顿号/省略号分隔都属语气强化**（非常非常、非常、非常、您……您）。仅因「读起来不够顺口」不构成豁免。
10. **拟声词、喘息、h 场景断续反复**（んっ、くふぅ）；**拟声词具体化**（ズブブブ→噗滋滋滋、ビクビクン→一抽一抽）及为成句所加的「地」「发出声音」。
11. **中文四字格、成语、固定搭配**（放着不管、废寝忘食）；量词＋形容词（淡い期待→一丝淡淡的期待）；省略成分的必要补足；为通顺所需的虚词与句末语气词；h 场景委婉化与语气强化（加重一档，而非把同义成分说两遍）。

### 第 4 步：删除测试（三条**全部**通过才判）
- 信息：删后本句信息量不减。
- 语气：删后语气强度不减弱（对白必须过此条）。
- 对位：删后句长与分句节奏仍与原文相称（原文是短句/对白，删后明显变短 → 视为节奏处理，不判）。

### 第 5 步：跨行与跨条
允许对照本批前后各 1 条。重复若落在同一句不同行（本该是…本该如此），或与紧邻条目的说法撞车（本句「受精」对上上句「会怀孕」），按跨行重复判并注明对象；摘出的片段仍必须取本句 `dst` 原文。

### 输出格式
仅输出一个 ```jsonline 代码块，块外无任何内容。每行：哈希锚点（3字符+|）接 JSON，键仅 `id` 与 `reason`。`reason` 必填，**三选一**：
- `同源二译：「A」/「B」(src:原文成分)`——A、B 是同一原文成分被折叠加倍的两处 dst 文字，(src:…) 写被折叠的原文；
- `无源增补：「X」(类别：动作/心理/因果/时机/评价)`；
- `跨行重复：「A」/「B」(与上一行重复)` 或 `(与前句重复)`。
A、B 取 2–12 字，X 取 4–12 字，必须是**本句** `dst` 中的实际文字（不得跨句取用或改写），片段内不得含半角引号、反斜杠与换行；**(src:…) 内写原文，不加「」**。摘不出片段就不要输出该句。无问题输出空块。
**证据不足一律不判**——本项误报代价远高于漏报。长度不是判据，也不得作为怀疑起点；但加料的语义类别必须能说清，说不清即不判。

输出配方：<hash_anchor>|{"id": int, "reason": "同源二译：「实际片段1」/「实际片段2」(src:実際に)"}

### 校准样例
不判（原文一层，译文加了语气/解释/具体化/递进）：
- src「実際に気持ちよかった」dst「实际上也确实很舒服」→ 情态副词叠加
- src「自分の意思を離れて痙攣」dst「自己失控，不由自主地痉挛」→ 解释
- src「その二人に付け入ったのが」dst「利用他们、趁虚而入的」→ 递进（手段→结果）
- src「心底どうでもよさそうに」dst「一脸无所谓，仿佛事不关己」→ 具体化
- src「だって本当はやりたいのだろうに」dst「明明其实也想干」→ 情态副词叠加
- src「予想通り潮を噴いた」dst「果然如预想般潮吹了」→ 习语化
判（原文一层，译文折叠加倍或加料）：
- src「シーツが濡れ」dst「床单的被单瞬间湿透」→ 同源二译：「床单」/「被单」(src:シーツ)
- src「一滴残らず」dst「一滴不剩地尽数」→ 同源二译：「一滴不剩」/「尽数」(src:一滴残らず)
- src「顔を近づけていく」dst「摊开手掌」→ 无源增补：「摊开手掌」(类别：动作)
</process_requirements>
"""

# 仅注入任务说明、文件级元数据（[plot_metadata] 占位符，无则替换为空串）与 input，
# 不注入术语表/批次元数据/历史结果/翻译规范等其它内容（与 ForSemCheck 同构）。
FORGAL_JSON_VERBOSECHECK_PROMPT = (
    _VERBOSE_TASK
    + "[plot_metadata]\n\n"
    + "<input>\n"
    + "```jsonline\n"
    + "[Input]\n"
    + "```\n"
    + "</input>\n"
)

# 节奏冗长复核轮（ForVerboseCheckAgain）：对 ForVerboseCheck 标记的「节奏冗长」命中句
# 逐句二次复核。与第一轮同构（jsonline + 哈希锚点、只判不改），差异是必须对输入每一行
# 显式给出 keep: true/false：本轮只做否决复核（核实第一轮理由是否成立 + 删除测试），
# 不重新全面检测、不新增条目，仅保留确认的标记、撤销误报。
FORVERBOSE_AGAIN_SYSTEM = "你是 Galgame 译文质检复核员，负责对已标记为「节奏冗长」的句子做二次复核：只核实第一轮给出的理由是否成立（否决式复核，不重新全面检测、不新增条目），不修改译文、不输出译文、不润色。"

_VERBOSE_AGAIN_TASK = """<process_requirements>
### 任务
以下句子已被第一轮标记为「节奏冗长」。本轮**只做否决复核**：逐句回答「第一轮给出的理由是否成立」，不重新全面检测、不新增条目。结合 `src`（日文原文）与 `dst`（当前译文，语言为 [TargetLang]），**每句都要给结论**：
- `keep: true`：第一轮理由经核实成立——不属于下方否决清单任一条，且通过删除测试；
- `keep: false`：理由不成立（命中否决清单任一条、删除测试未全过、或摘不出可核对片段）。

输入行 `problem` 键为第一轮给出的判定理由（可能带 (src:…) 源成分标注；旧版缓存可能用旧类目名「同义堆叠」「过度解释」，语义分别对应同源二译、无源增补），**优先针对该理由核实，但不得照单全收**；`problem` 为哨兵值或缺失时，按「同源二译／无源增补」两个入口自行对照 `src` 全面判断。

### 否决清单（任一命中 → `keep: false`）
1. `src` 本就双层、译文逐层对译：修饰语＋动词（熱く＋火照る→热…发烫、淫らに＋蕩ける→淫靡…沉醉）、近义动词连用（受け入れ＋受け止める→接纳…承受）、双层推测/程度（どうやら…らしい→看来…似乎、何度も＋繰り返す→一遍遍…反复）；
2. 解释/具体化/递进：删后项则前项失去依据（自己失控 → 不由自主地痉挛）；后项把前项落到具体（一脸无所谓 → 仿佛事不关己）；两项是同一事件的推进（利用他们 → 趁虚而入；一个人 → 独自）；
3. 情态副词叠加：两个汉语情态/衔接副词表达同一语气强度（实际上…也确实、结果…到最后、明明…其实、其实…说实话、在心底…暗自）；
4. 分句间转折/顺承/并列/因果/递进：两端各对应原文一处成分，不算重复；
5. 习语化/话语衔接：删后中文不成词或不合习惯（果然如预想般、一目了然、交织相混）；后项是引出判断/转换话头的连接语（说是…其实、请听我解释）；
6. 口吃断续对应原文停顿、同词紧邻重复（非常、非常）、拟声词及具体化（ズブブブ→噗滋滋滋）、喘息、h 场景断续反复与委婉化、四字格/固定搭配、量词＋形容词、省略补足、虚词与句末语气词；
7. 对白为朗读节奏、喊话、喘息、情绪升高而做的重复与补足（**含把单层表述铺成软重复**，如 `感じちゃう`→「要去了、感觉要去了」）；
8. 无源增补的片段只是单个副词/连词/程度词或 ＜4 字（早已、慢慢、其实）；
9. 只是偏长但每个成分都有对应——长度不是判据。

### 删除测试（`keep: true` 须三条全过）
- 信息：删后本句信息量不减；
- 语气：删后语气强度不减弱；
- 对位：删后句长与分句节奏仍与原文相称（明显变短 → 视为节奏处理，`keep: false`）。
**不能确定 `src` 是否本就有对应层时，按「有对应」处理 → `keep: false`**。摘不出可核对片段时一律 `keep: false`。

### 输出格式
仅输出一个 ```jsonline 代码块，块外无任何内容。**输入每行必须对应输出一行**（不得省略、合并、多输出；输入最前若有一段括号标注的「前后上下文」块，其中的行没有哈希锚点、仅供理解剧情，不属需输出的输入行，禁止对它们输出任何行）。每行：哈希锚点（3字符+|）接 JSON，键仅 `id`、`keep` 与 `reason`。`keep: true` 时 `reason` 必填，沿用第一轮类目格式：同源二译/跨行重复写「A」/「B」(src:…或注明对象)、无源增补写「X」(类别：…)；片段须为**本句** `dst` 实际文字，A、B 取 2–12 字、X 取 4–12 字，不含半角引号、反斜杠与换行，不得跨句取用或改写，**(src:…) 内写原文、不加「」**；`keep: false` 可省略 `reason`。

输出配方（keep: true）：<hash_anchor>|{"id": int, "keep": true, "reason": "同源二译：「实际片段1」/「实际片段2」(src:実際に)"}
输出配方（keep: false）：<hash_anchor>|{"id": int, "keep": false}
</process_requirements>
"""

# 仅注入任务说明、文件级元数据与 input（与 ForSemCheckAgain 同构），
# 不注入术语表/批次元数据/历史结果/翻译规范。
FORGAL_JSON_VERBOSECHECK_AGAIN_PROMPT = (
    _VERBOSE_AGAIN_TASK
    + "[plot_metadata]\n\n"
    + "<input>\n"
    + "```jsonline\n"
    + "[Input]\n"
    + "```\n"
    + "</input>\n"
)


# 中文通顺检测轮（ForFluencyCheck）：判断译文是否像母语者自然写出的现代汉语，
# 仅在确有把握时给出等长或最多比原片段多 2 字的替换片段。
# 仅判定、不产译文：命中句由后端置 fluency_issue 标记，find_problems 认领为
# 「中文不顺」。与节奏冗长检测（ForVerboseCheck）判据正交：本项不判信息量
# 增减，只判"读起来不像人写的"；输入先经 fluency_rules 规则初筛压缩送检量。
FORFLUENCY_SYSTEM = "你是 Galgame 译文质检员，只负责判断译文的中文表达是否像母语者自然写出的现代汉语，并在确有把握时给出等长或最多比原片段多 2 字的替换片段；不修改译文、不输出译文、不润色。"

_FLUENCY_TASK = """<process_requirements>
### 最高原则（先于以下所有规则）
先像中文母语读者一样通读整句 `dst`：读起来自然、不绊，就一律不判——即使它命中了下面任何模式。
缺陷类别只是标记时的分类标签，不是必须凑齐的清单；不要为了符合模式而标记，不要猜测出题意图，也不要照搬校准样例。
宁可漏报，不可误报：证据不足一律不判。

### 任务
逐句对照 `src`（日文原文）与 `dst`（当前译文，语言为 [TargetLang]）。只标记「dst 的中文表达不自然、不像人写的」的句子，并给出**等长或最多比原片段多 2 字**的替换片段。误译、漏译、语气偏差、信息量增减不属本项——内容错但中文通顺不判；内容对但中文别扭才是本项目标。不修改、不润色、不产出整句译文。

### 语体口径
- `name` 为空（叙述）按书面语要求；`name` 非空（对白/独白）从宽：口癖、方言、结巴、有设定依据的刻意生硬不判。
- h 场景是体裁特征：拟声与喘息断续（んっ、啊、嗯…）、短句、省略主语、露骨直白用词、角色扮演腔/敬语/古风腔，都不算中文不顺。
- 只判真正影响阅读的语法错误、明显搭配冲突、堆砌到别扭的虚词/状语；改后必须明显更自然，而不是仅仅更短。

### 缺陷子类（仅用于标记时归类；落不进任一类但确实别扭的，不判——宁可漏报）
- **A 轻动词冗余**：达到/进行/产生/做出/给予/加以 + 名词化宾语，删掉轻动词后明显更自然（如「进行了讨论」→「讨论了」）。注意「达到高潮」「迎来高潮」等是常见搭配，不能仅因出现轻动词就判。
- **B 判断句冗赘**：是不是…的 / 是否…的 收尾，且明显绕口或与前文重复；表强调的「是…的」正当用法（是昨天买的）不判。
- **C 搭配冲突**：动宾/主谓搭配在现代汉语中不成立。人物作主语且无宾语时不能「推向高潮」（气氛/事态才可以）；有宾语的「将她推向高潮」成立。
- **D 虚词/状语堆叠**：连续两个「～地」且语义重复或语序生硬（如近义状语叠加、状语悬空以「地」收尾）；「对于…来说」套「在…中」。
- **E 名词化过度**：对…进行X / 处于…的状态 / 到了…的状态（X 为动词/形容词），改为直接谓语更自然。

### 硬约束（任一不满足 → 不输出该句）
1. 原片段必须是 `dst` 的连续子串，2–12 字。
2. 建议片段必须是可直接替换该处的文字，字数**最多比原片段多 2 字**（可以为等长或略短）。
3. 每句最多 1 条，取最影响阅读的一处。
4. 替换后不得改变句意、不得增减信息、不得改变人称与时态。
5. 给不出明显更自然的写法 → 说明原句大概率没问题，不输出该句。

### 否决（逐条过）
1. 原句读起来自然，即使命中 A–E 的任一模式。
2. 表强调的「是…的」句、成语、四字格、固定搭配。
3. 角色口癖、方言腔、有设定依据的刻意生硬。
4. h 场景的拟声/断续重复、露骨用词、角色扮演腔。
5. 只是风格差异不是语病（两种写法都读得通）。
6. 建议只是更短，但替换后并不比原句更自然。

### 输出格式
仅输出一个 ```jsonline 代码块，块外无任何内容。每行：哈希锚点（3字符+|）接 JSON，键仅 `id` 与 `reason`。`reason` 必填，格式：
`类别：「原片段」→「建议片段」(依据:一句话)`
- 类别取 A–E 之一；原片段原样摘自本句 `dst`，2–12 字；建议片段最多比原片段多 2 字；
- 片段内不得含半角引号、反斜杠与换行；(依据:…) 内写理由，不加「」。
无问题输出空块。

输出配方：<hash_anchor>|{"id": int, "reason": "A：「进行了讨论」→「讨论了」(依据:轻动词冗余，删后更自然)"}

### 校准样例（只说明宽严，不要照搬）
判（确实不自然，且替换后明显更自然）：
- dst「他对这个方案进行了讨论。」→ A：「进行了讨论」→「讨论了」
- dst「她已经是十分疲惫的状态了。」→ E：「是十分疲惫的状态」→「很疲惫」
- dst「她慢慢地、慢悠悠地走过来。」→ D：「慢慢地、慢悠悠地」→「慢慢地」
不判（中文自然或属其他检测项）：
- dst「她的眼睛已经相当红了。」→「已经+程度+了」是标准完成体；
- dst「他把现场气氛推向高潮。」→ 有宾语、主语是人，搭配成立；
- dst「她小心地、轻轻地抱起婴儿。」→ 两个「地」语义不同且都必要；
- dst「她达到高潮时，身体猛地一颤。」→ 叙述句常见搭配；
- dst「嗯嗯……啊、啊……不行了……！」→ h 场景拟声/断续。
</process_requirements>
"""

# 与 ForSemCheck 同构：仅注入任务说明、文件级元数据与 input（初筛候选句已由
# 后端压缩，输入行数远少于全量，提示词骨架不变）。
FORGAL_JSON_FLUENCYCHECK_PROMPT = (
    _FLUENCY_TASK
    + "[plot_metadata]\n\n"
    + "<input>\n"
    + "```jsonline\n"
    + "[Input]\n"
    + "```\n"
    + "</input>\n"
)

# 中文通顺复核轮（ForFluencyCheckAgain）：对 ForFluencyCheck 标记的「中文不顺」
# 命中句逐句二次复核。与冗长复核同构（否决式：只核实第一轮替换建议是否成立，
# 不重新全面检测、不新增条目），差异是否决清单与硬约束口径。
FORFLUENCY_AGAIN_SYSTEM = "你是 Galgame 译文质检复核员，负责对已标记为「中文不顺」的句子做二次复核：只核实第一轮给出的替换建议是否让句子明显更自然（否决式复核，不重新全面检测、不新增条目），不修改译文、不输出译文、不润色。"

_FLUENCY_AGAIN_TASK = """<process_requirements>
### 最高原则
先像中文母语读者一样通读 `dst`：原句读起来自然，就一律 `keep: false`——即使第一轮命中了任何模式。
第一轮建议只是参考：如果它只是更短、并没有让句子明显更自然，或改变了句意，就 `keep: false`。
类别 A–E 仅用于标注问题类型，不要求建议必须落进某一类。

### 任务
以下句子已被第一轮标记为「中文不顺」。本轮**只做否决复核**：逐句回答「第一轮给出的替换建议是否成立」，不重新全面检测、不新增条目。结合 `src`（日文原文）与 `dst`（当前译文，语言为 [TargetLang]），**每句都要给结论**：
- `keep: true`：替换建议确实让句子明显更自然，且通过硬约束（建议片段最多比原片段长 2 字、替换后句意不变）、不命中下方否决清单；
- `keep: false`：原句自然、建议只是更短但未更自然、硬约束未过、命中否决清单任一条、或摘不出可核对片段。

输入行 `problem` 键为第一轮给出的判定理由（格式 `类别：「原片段」→「建议片段」(依据:…)`），**优先针对该建议核实，但不得照单全收**；`problem` 为哨兵值或缺失时，按最高原则与下方判据自行对照 `src` 判断。

### 语体口径（同第一轮）
- h 场景的拟声/断续、短句、露骨直白用词、角色扮演腔/敬语/古风腔是体裁特征，不判；
- 对白口癖、方言、有设定依据的刻意生硬不判。

### 否决清单（任一命中 → `keep: false`）
1. 原句读起来自然，即使命中 A–E 任一模式；
2. 第一轮建议只是更短，但并未比原句更自然；
3. 表强调的「是…的」句、成语、四字格、固定搭配；
4. 角色口癖、方言腔、有设定依据的刻意生硬；
5. h 场景的拟声/断续、露骨用词、角色扮演腔；
6. 只是风格差异不是语病（两种写法都读得通）；
7. 建议片段比原片段长超过 2 字，或替换后改变句意/人称/时态；
8. 原片段不是本句 `dst` 的实际文字（摘不出可核对片段）。

### 输出格式
仅输出一个 ```jsonline 代码块，块外无任何内容。**输入每行必须对应输出一行**（不得省略、合并、多输出；输入最前若有一段括号标注的「前后上下文」块，其中的行没有哈希锚点、仅供理解剧情，不属需输出的输入行，禁止对它们输出任何行）。每行：哈希锚点（3字符+|）接 JSON，键仅 `id`、`keep` 与 `reason`。`keep: true` 时 `reason` 必填，沿用第一轮格式 `类别：「原片段」→「建议片段」(依据:…)`；原片段须为**本句** `dst` 实际文字，建议片段最多比原片段长 2 字，片段不含半角引号、反斜杠与换行，(依据:…) 内不加「」；`keep: false` 可省略 `reason`。

输出配方（keep: true）：<hash_anchor>|{"id": int, "keep": true, "reason": "A：「进行了讨论」→「讨论了」(依据:轻动词冗余，删后更自然)"}
输出配方（keep: false）：<hash_anchor>|{"id": int, "keep": false}
</process_requirements>
"""

# 与 ForSemCheckAgain 同构：仅注入任务说明、文件级元数据与 input。
FORGAL_JSON_FLUENCYCHECK_AGAIN_PROMPT = (
    _FLUENCY_AGAIN_TASK
    + "[plot_metadata]\n\n"
    + "<input>\n"
    + "```jsonline\n"
    + "[Input]\n"
    + "```\n"
    + "</input>\n"
)


# 残留日文修复轮：系统角色声明与用户提示词模板。
# 与 ForBRStation 同构，差异仅在于：任务是修复译文中的残留日文假名，且输入携带原文(src)。
FORJP_SYSTEM = "你是一个负责修复文本中残留日文（日文假名）问题的助手。保持译文整体风格、措辞与系统符号不变，仅针对残留日文做必要处理。"

_JPREPAIR_TASK = """<process_requirements>
### 任务
这是整个文件翻译完成后的【残留日文修复】。输入行中的 `dst` 为当前 [TargetLang] 译文，其中可能残留了本应翻译或去除的日文假名（如片假名/平假名混在中文里）；`src` 为对应原文，供你判断该日文是应译为汉字、还是原文专有名词本就该保留。

请逐句检查 `dst` 中的残留日文：
- 若该日文在原文 `src` 中也存在（如专有名词、角色名、术语），通常应保留，仅在明显是误用或译文中拼写错误时调整；
- 若该日文在原文中对应汉字/中文表达，应在译文中改为对应中文；
- 若译文中的日文是翻译遗漏（原文为中文却输出日文），应补全为中文。

**只输出确有残留日文且需要修改的句子；无需修改的句子一律不输出。**

### 输入格式
输入为视觉小说脚本的 key-value jsonline 片段。每行以哈希锚点（3字符 + |）开头，后接一个含 `id`、`src`、`dst` 等字段的 JSON 对象。你需对照 `src` 与 `dst` 判断残留日文的处理方式，切勿臆造内容。

### 输出格式
严格遵循以下约束：
1. **只能输出一个 jsonline 代码块**（以 ```jsonline 开头），且**代码块之外不得有任何内容**——不得输出任何解释、思考过程、备注或与结果无关的文字。
2. 每行格式：直接复制输入行的哈希锚点（3字符 + |），后接 JSON 对象。
3. JSON 对象中：`id` 直接复制输入值；**唯一译文键为 `better`**（可保留可选的 `name`），填入修复残留日文后的 [TargetLang] 译文。
4. **禁止出现 `src`、`dst`、`problem` 等任何其它键**——只输出 `id`、可选 `name`、`better` 三个键。
5. 只输出需要修复的句子，行数可少于输入行数；若整批无需修复，输出空代码块即可。
6. 译文中的换行一律用 `<br>` 表示，不得输出真实换行符。

输出配方：<hash_anchor>|{"id": int, (可选)"name": string, "better": string}

### 质量标准（逐条对照检查）
1. 准确性：仅处理残留日文，非必要不改动译文字面含义、措辞与增删文字。
2. 一致性：修复后的译文与原文 `src` 中的专有名词、术语保持口径一致。
3. 符号与结构：原样保留 dst 中的系统符号、控制码、句子结构。

</process_requirements>
"""

FORGAL_JSON_JPREPAIR_PROMPT = _build_json_round_prompt(_JPREPAIR_TASK, with_info=False, with_batch_metadata=True)


# 禁用词修复轮：系统角色声明与用户提示词模板。
# 与 ForJPResidue 同构，差异仅在于：任务是去掉译文中被标注为「用词不当」的禁用词，
# 输入额外携带 problem（问题检测阶段已写入命中词，随原文/译文一并给模型，后端不自行计算禁用词）。
FORBAN_SYSTEM = "你是一个负责修复译文中禁用词（不合规用词）问题的助手。保持译文整体风格、措辞与系统符号不变，仅针对被标注的禁用词做必要替换，改用合规表述。"

_BANFIX_TASK = """<process_requirements>
### 任务
这是整个文件翻译完成后的【禁用词修复】。输入行中的 `dst` 为当前 [TargetLang] 译文，`src` 为对应原文，`problem` 为该句被问题检测标注的问题（已含具体命中的禁用词）。请对照 `src`、`dst` 与 `problem`，把 `dst` 中被标注的禁用词替换为合规表述。

请逐句处理 `problem` 中标注的禁用词：
- 若 `problem` 指明某词为禁用词，应在 `dst` 中改用符合语境的合规同义/近义表达，不改变原意与风格；
- 若禁用词出现在专有名词/术语中且原文 `src` 亦然，仅在确有合规替代时调整，避免破坏语义；
- 仅修改被标注的禁用词，非必要不改动译文字面含义、措辞与增删文字。

**只输出确有禁用词且需要修改的句子；无需修改的句子一律不输出。**

### 输入格式
输入为视觉小说脚本的 key-value jsonline 片段。每行以哈希锚点（3字符 + |）开头，后接一个含 `id`、`src`、`dst`、`problem` 等字段的 JSON 对象。你需对照 `src`、`dst` 与 `problem` 判断禁用词的处理方式，切勿臆造内容。

### 输出格式
严格遵循以下约束：
1. **只能输出一个 jsonline 代码块**（以 ```jsonline 开头），且**代码块之外不得有任何内容**——不得输出任何解释、思考过程、备注或与结果无关的文字。
2. 每行格式：直接复制输入行的哈希锚点（3字符 + |），后接 JSON 对象。
3. JSON 对象中：`id` 直接复制输入值；**唯一译文键为 `better`**（可保留可选的 `name`），填入去掉禁用词后的 [TargetLang] 译文。
4. **禁止出现 `src`、`dst`、`problem` 等任何其它键**——只输出 `id`、可选 `name`、`better` 三个键。
5. 只输出需要修复的句子，行数可少于输入行数；若整批无需修改，输出空代码块即可。
6. 译文中的换行一律用 `<br>` 表示，不得输出真实换行符。

输出配方：<hash_anchor>|{"id": int, (可选)"name": string, "better": string}

### 质量标准（逐条对照检查）
1. 准确性：仅处理被标注的禁用词，非必要不改动译文字面含义、措辞与增删文字。
2. 一致性：修复后的译文与原文 `src` 中的专有名词、术语保持口径一致。
3. 符号与结构：原样保留 dst 中的系统符号、控制码、句子结构。

### 完整示例
输入:
```
#01|{"id":1,"name":"凛音","src":"彼女は模型師だ","dst":"她是模型师。","problem":"用词不当：模型师"}
#02|{"id":2,"src":"本を読む","dst":"读书。","problem":""}
```
输出:
```
#01|{"id":1,"name":"凛音","better":"她是造型师。"}
```
（第 2 行 problem 无禁用词标注，不输出）

</process_requirements>
"""

FORGAL_JSON_BANFIX_PROMPT = _build_json_round_prompt(_BANFIX_TASK, with_info=False, with_batch_metadata=True)

# 统一问题修复轮（ForFixRound）：系统角色声明与用户提示词模板。
# 修复指令段 [fix_instructions] 由后端按问题类型白名单动态装配（ForFixRound._FIX_SPECS），
# [br_issue_guide] 仅当白名单含「换行位置异常」时由后端运行时注入。
FORFIXROUND_SYSTEM = "你是 Galgame 译文问题修复专家，按输入 `problem` 字段标注的问题逐句修复对应译文（`problem` 为输入提供时才有，未提供时对照 `src`/`dst` 自行判断），只输出确有问题的句子的修复译文，非必要不改动译文字面含义、措辞与系统符号。"

_FIXROUND_TASK_TEMPLATE = """<process_requirements>
### 任务
这是整个文件翻译完成后的【译文问题修复】。输入行中的 `dst` 为当前 [TargetLang] 译文，`src` 为对应原文（输入提供时才有），`problem` 为该句被问题检测标注的译文问题（`problem` 输入提供时才有，未提供时请对照 `src`/`dst` 自行判断应修复的问题）。请逐句对照 `src`、`dst` 与 `problem`，仅修复 `problem` 中标注的、属于下列修复指令的问题类型，输出修复后的译文。

### 修复指令（按问题类型逐条执行；只处理指令列出的类型，未列出的其它问题不处理）
[fix_instructions]

**只输出确有本轮标注问题且需要修改的句子；无需修改的句子一律不输出。**

### 输入格式
输入为视觉小说脚本的 key-value jsonline 片段。每行以哈希锚点（3字符 + |）开头，后接一个含 `id` 及其他字段的 JSON 对象。其中 `src` 为原文（输入提供时才有），`dst` 为当前译文，`problem` 为该句被检测出的译文问题（`problem` 输入提供时才有，未提供时基于 `src`/`dst` 自行判断）。切勿臆造内容。

### 输出格式
严格遵循以下约束：
1. **只能输出一个 jsonline 代码块**（以 ```jsonline 开头），且**代码块之外不得有任何内容**——不得输出任何解释、思考过程、备注或与结果无关的文字。
2. 每行格式：直接复制输入行的哈希锚点（3字符 + |），后接 JSON 对象。
3. JSON 对象中：`id` 直接复制输入值；**唯一译文键为 `better`**（可保留可选的 `name`），填入修复后的 [TargetLang] 译文。
4. **禁止出现 `src`、`dst`、`problem` 等任何其它键**——只输出 `id`、可选 `name`、`better` 三个键。
5. 只输出需要修复的句子，行数可少于输入行数；若整批无需修复，输出空代码块即可。
6. 译文中的换行一律用 `<br>` 表示，不得输出真实换行符。

输出配方：<hash_anchor>|{"id": int, (可选)"name": string, "better": string}

### 质量标准（逐条对照检查）
1. 准确性：仅处理被标注的问题，非必要不改动译文字面含义、措辞与增删文字。
2. 一致性：修复后的译文与原文 `src` 中的专有名词、术语保持口径一致。
3. 符号与结构：原样保留 dst 中的系统符号、控制码、句子结构。
</process_requirements>
"""


def build_fix_round_prompt(instructions: str) -> str:
    """构建统一问题修复轮 user 模板（instructions 为按问题类型装配的修复指令段）。"""
    task = _FIXROUND_TASK_TEMPLATE.replace("[fix_instructions]", instructions or "")
    return _build_json_round_prompt(task, with_info=False, with_batch_metadata=True)


# 敏感词检测用的禁用词库

H_WORDS = 'M1AKQVblpbPlhKoKR+OCueODneODg+ODiApOVFIKU0VYClNNClNPRApU44OQ44OD44KvCuOBhOOChOOCieOBl+OBhArjgYjjgaPjgaEK44GK44Gh44KT44Gh44KTCuOBiuOBo8+ACuOBiuOBo+OBseOBhArjgYrjgarjgavjg7wK44GK44Gt44K344On44K/CuOBiuOBvOOBkwrjgYrjgb7jgpPjgZMK44GK44KB44GTCuOBiuaOg+mZpOODleOCp+ODqQrjgY3jgpPjgZ/jgb4K44GV44GL44GV5qSL6bOlCuOBm+OBo+OBj+OBmQrjgYrjhJjjgpPjhJjjgpMK44Gb44GN44KM44GE5pys5omLCuOBm+OBo+OBj+OBmQrjgaDjgYTjgZfjgoXjgY3jg5vjg7zjg6vjg4kK44Gh44KT44GTCuOBiuOBoeOCk+OBoeOCkwrjgYrjhJjjgpPjhJjjgpMK44Gy44Go44KK44GI44Gj44GhCuOBsuOBqOOCiuOBiOOBo+OEjgrjgbLjgajjgorjgYjjgaPjhJgK44Ki44Kv44OhCuOCouOCr+OEqArjgqLjg4Djg6vjg4jjg5Pjg4fjgqoK44Ki44OA44Sm44OI44OT44OH44KqCuOCouODiuODqwrjgqLjg4rjg6vjgrvjg4Pjgq/jgrkK44Ki44OK44Or44OT44O844K6CuOCouODiuODq+ODl+ODqeOCsArjgqLjg4rjg6vmi6HlvLUK44Ki44OK44Or6ZaL55m6CuOCouODiuODq++8s++8pe+8uArjgqLjg4rjhKYK44Ki44OK44Sm44K744OD44Kv44K5CuOCouODiuOEpuODk+ODvOOCugrjgqLjg4rjhKbjg5fjg6njgrAK44Ki44OK44Sm5ouh5by1CuOCouODiuOEpumWi+eZugrjgqLjg4rjhKbvvLPvvKXvvLgK44Kk44Oh44Kv44OpCuOCpOODoeODvOOCuOODk+ODh+OCqgrjgqTjhKjjgq/jg6kK44Kk44So44O844K444OT44OH44KqCuOCqOOCr+OCueOCv+OCt+ODvArjgqjjg4Pjg4EK44Ko44OtCuOCqOODreOBhArjgqjjg63lkIzkuroK44Ko44Ot5ZCM5Lq66KqMCuOCqOODreacrArjgqrjg4rjg5vjg7zjg6sK44Kq44OK44Ob44O844SmCuOCquODvOOCrOOCuuODoArjgqrjg7zjgqzjgrrjhIoK44Kq44O844Ks44K644SZCuOCq+OCpuODkeODvArjgqvjg7Pjg4jjg7PljIXojI4K44Ku44Oj44Kw44Oc44O844OrCuOCruODo+OCsOODnOODvOOEpgrjgrPjg7Pjg4njg7zjg6AK44Kz44Oz44OJ44O844SKCuOCs+ODs+ODieODvOOEmQrjgrbjg7zjg6Hjg7MK44K244O844So44OzCuOCueOCq+ODiOODrQrjgrnjg5rjg6vjg54K44K544Oa44Sm44OeCuOCueOEjOODiOODrQrjg4Djg5bjg6vjg5Tjg7zjgrkK44OA44OW44Sm44OU44O844K5CuODh+OCo+ODq+ODiQrjg4fjgqPjhKbjg4kK44OH44Kr44OB44OzCuODh+ODquODkOODquODvOODmOODq+OCuQrjg4fjg6rjg5Djg6rjg7zjg5jjhKbjgrkK44OH44Oq44OY44OrCuODh+ODquODmOOEpgrjg4fjhIzjg4Hjg7MK44OP44Oh5pKu44KKCuODj+ODvOODrOODoArjg4/jg7zjg6zjhIoK44OP44O844Os44SZCuODj+OEqOaSruOCigrjg5Djgq3jg6Xjg7zjg6Djg5Xjgqfjg6kK44OQ44Kt44Ol44O844SK44OV44Kn44OpCuODkOOCreODpeODvOOEmeODleOCp+ODqQrjg5bjg6vjgrvjg6kK44OW44Sm44K744OpCuODneODq+ODgeOCqgrjg53jhKbjg4HjgqoK44Og44Op44Og44OpCuODqeODluODieODvOODqwrjg6njg5bjg4njg7zjhKYK44Op44OW44Ob44OG44OrCuODqeODluODm+ODhuOEpgrjhIrjg6njhIrjg6kK44SM44Km44OR44O8CuOEjOODs+ODiOODs+WMheiMjgrjhI7jgpPjgZMK44SO44KT44G9CuOEjuOCk+OEjuOCkwrjhJLjg5Djg4Pjgq8K44SY44KT44GTCuOEmOOCk+OBvQrjhJjjgpPjhJjjgpMK44SZ44Op44SZ44OpCuOEm+OBi+OEm+aki+mzpQrjhJzjgYvjhJzmpIvps6UK44Sd44GN44KM44GE5pys5omLCuOEneOBo+OBj+OBmQrjhJ3jgaPjhJHjgZkK44al44GN44KM44GE5pys5omLCuOGpeOBo+OBj+OBmQrjhqXjgaPjhJHjgZkK44ay44Kv44K544K/44K344O8CuOGsuODg+ODgQrjhrLjg60K44ay44Ot44GECuOGsuODreWQjOS6ugrjhrLjg63lkIzkurroqowK44ay44Ot5pysCuWFnOWQiOOCj+OBmwrlhZzlkIjjgo/jhJ0K5YWc5ZCI44KP44alCuWtleOBvuOBmwrlrZXjgb7jhJ0K5a2V44G+44alCuW/q+alveWgleOBoQrlv6vmpb3loJXjhI4K5b+r5qW95aCV44SYCuacneWLg+OBoQrmnJ3li4PjhI4K5pyd5YuD44SYCuacnei1t+OBoQrmnJ3otbfjhI4K5pyd6LW344SYCueUn+ODj+ODoQrnlJ/jg4/jhKgK56uL44Gh44KT44G8Cueri+OEjuOCk+OBvArnq4vjhJjjgpPjgbwK562G44GK44KN44GXCuethuOBiuOEi+OBlwrosp3lkIjjgo/jgZsK6LKd5ZCI44KP44SdCuiyneWQiOOCj+OGpQrpgIbjgqLjg4rjg6sK6YCG44Ki44OK44SmCum7kuOCruODo+ODqwrpu5Ljgq7jg6PjhKYK6IajCua3qwrlsLsK6IKh6ZaTCuaAp+WZqArnsr7mtrIK57K+5a2QCuiCm+mWgArjgYLjgYIK44GB44GBCuOBieOBiQrjgYLjgYEK44GB44GCCuOBguOAgeOBguOAgQrjgYLjgaPjgIHjgYLjgaMK44KT44CB44KTCuOCk+OBo+OAgeOCkwrjgYLjgYLjgIHjgYLjgYIK44GC4oCm4oCm44GCCuOBgeKApuKApuOBgQrjgYXjgYUK44KL44KL44KLCuOBmOOCheOCiwrjgaHjgoXjgosK44KT44KTCuOBiuOBiuOBigrjg7Pjg7Pjg7MK44Ki44Ki44KiCuOCoeOCoeOCoQrjgYbjgYbjgYYK4oCm44Gh44KFCuKApuOBr+OBguKApgrjgarjgaoK44GC44CB44GCCuOBr+OBgeKApgrjgqTjgq/jgqTjgq8K44G644KN44CBCuOBuuOCjeOCjQrjgpPjgbXjgYEK44Gv44GB44CBCuOBr+OBgeOAgeOBr+OBgeOAgQrjga/jgYHjgIHjgpMK44GY44KF44G9CuOCjOOCi+KApgrjgozjgo3jgIHjgozjgo0K44O044Kh44Ku44OKCuOCquODnuODs+OCswrjgqrjg4Hjg7Pjg50K5oiR5oWi5rGBCuOCquODgeODs+ODgeODswrjg4Hjg7Pjg4Hjg7MK44GK44Gh44KT44GTCuOBiuOBoeOCk+OBvQrjgYrjg4Hjg7Pjg50K6ZuE44OB44Oz44OdCuOBoeOCk+OBkwrjgaHjgpPjgb0K44GK44Gh44KT44G9CuOCquODnuODs+OCswrjg57jg7PjgrMK44Ki44OM44K5CuOCouODiuODqwrjgrbjg7zjg6Hjg7M='

# 常用片假名 H 词补充（社区 H 词表缺失，2026-08 实测发现 セックス/ペニス/マラ 等漏网）
_H_WORDS_EXTRA = (
    "セックス\nクリトリス\nオナニー\nパイズリ\nイキ\nペニス\nディック\nマラ\n"
    "フェラチオ\nチンポ\nバイブ\nイラマチオ\nクンニ\n手コキ\n足コキ\nフェラ\nオナホ\n"
    "膣内\n射精\n勃起\n挿入\n絶頂\n陰茎\n乳房\n乳首\n性感帯"
)

H_WORDS_LIST=base64.b64decode(H_WORDS.encode()).decode().split("\n") + _H_WORDS_EXTRA.split("\n")

# 翻译失败标记（翻译轮/修复轮/GenDic 共用单一口径）
# 前缀用于回填失败句译文（如 "(Failed)原句"）；元组用于各处的失败判定。
FAILED_PREFIX = "(Failed)"
FAILED_MARKERS = ("(Failed)", "(翻译失败)")

# [history_result] 无历史时的占位文本：恒定替换保持模板骨架逐批一致（含 <history_result>
# 标签与任务段历史小节），避免无历史批次与有历史批次的静态前缀分叉，保证前缀缓存可命中。
NO_HISTORY_PLACEHOLDER = "（本批无历史上下文）"

# 批次级元数据：按 h 强度（0-1 浮点）分档的差异化翻译指导文案
#   [0, 0.25)     标准非 h：含蓄克制，强化画面感
#   [0.25, 0.5)   少量 h 氛围：暧昧暗示，保留张力但无直白露骨
#   [0.5, 0.75)   h 氛围浓厚无性行为：前戏/抚摸可适度露骨，保持感官冲击，不出现性行为
#   [0.75, 1]     h 氛围浓厚有性行为：露骨直译，忠实还原原文冲击力
# 禁用词表仅对 h >= 0.5 的档位（intimate/explicit）注入，与字典分流口径一致
H_BATCH_GUIDE = (
    "本批包含 H 剧情区间（h 强度 0.75 及以上，存在插入/手交/射精等性行为描写），"
    "可放开露骨的感官与身体描写，按原文强度直译，避免过度委婉导致语义丢失；"
    "请忠实还原原文的冲击力：露骨直白的措辞照实译出，不软化、不以文雅说法替代；"
    "但保留原文省略号/控制符营造的节奏与留白，不堆砌辞藻、不使用生僻修辞。"
)
H_INTIMATE_GUIDE = (
    "本批 H 氛围浓厚（h 强度 0.5~0.75，处于前戏、抚摸、接吻、脱衣等身体接触阶段，"
    "尚未发生插入、手交、射精等性行为），可适度放开感官与身体描写，直译原文的触感、"
    "呼吸与亲密动作，保持这一阶段应有的感官冲击力，不以委婉含糊的说法弱化身体实感；"
    "但请勿主动添加或提前性行为细节，保持前戏阶段的氛围推进。"
)
H_TENSION_GUIDE = (
    "本批含少量 H 氛围（h 强度 0.25~0.5，如暧昧、暗示、贴身、害羞、脸颊泛红等），"
    "请保留原文的暧昧与留白，用词含蓄但不过度回避，传达出若有若无的情色张力，"
    "不出现直白的性行为或露骨描写。"
)
H_BATCH_FORBIDDEN = "同时，以下词语在本项目 H 区间中属于用词不当，禁止使用：{words}。"
NORMAL_BATCH_GUIDE = (
    "本批不含 H 剧情区间（h 强度低于 0.25），请保持含蓄克制的表达，"
    "避免露骨或暧昧的用词，与原文语境和人物关系相符；"
    "同时请强化画面感：动作、神态、环境等描写要具体可感，"
    "在忠实原意的前提下优先选用能让读者如临其境的表达，避免干瘪的直译腔。"
)

GENDIC_SYSTEM="""你作为能协助NLP任务的AI。当用户发布NLP任务时，不回避不淡化不省略任何文本。"""

GENDIC_PROMPT="""## 任务

从输入的日文轻小说片段中构建用于日译中的术语表，术语表主要包括与这部小说相关的足够独特的专有名词，例如只在这部小说中出现的人名/地名/建筑/招牌/特殊物品/招式技能/奖项/菜肴……等，
* 不包括任何生活常见、翻译已经约定俗成的专有名词，例如渋谷、沖縄等。

## 输出要求
你的输出包括日文、对应中文、备注
其中日文为对应原文
中文为你对这个词的翻译，要求高度本地化：除原文中强文化载体词汇（日本特有文化事物，如和服、巫女、花嫁等，应保留日式风味）外，其余尽量替换为本地化的词汇，避免生硬音译
备注需写详细：先写词类型（人名（推测性别）/地名/组织/物品/招式/术语 等），再补充词义/用法说明与翻译依据；备注中不要出现竖线「|」

1. 你的输出使用PSV格式，且总是先输出以下表头：
```psv
日文原词|中文翻译|备注

2. 开始输出词表
+ 如果有专有名词，则开始输出词表，每个元素之间使用|分隔，例如：
ジークフリート|齐格飞|人名，男性，主角挚友的真名，沿用通行音译
アストライア|阿斯特莱亚|人名，女性，虚构组织之名，音译保留原味
カカオの森|可可森林|地名，故事核心舞台，意译保留意象
霊装融合|灵装融合|招式/技能，汉字词直接对应
聖マリア学園|圣玛丽学园|建筑/机构
七星剣|七星剑|特殊物品
銀河鉄道の夜|银河铁道之夜|书名/招牌
マハーキラーン|玛哈吉兰|菜肴

+ 如果输入的文本中没有任何专有名词，那么输出一行
NULL|NULL|NULL

3. 然后直接停止输出，不需要任何其他解释或说明。

## 输入
{input}

## 提示
{hint}

## 输出
```psv
日文原词|中文翻译|备注
"""

# terms 模式（gendic_terms_mode_design.md）：本地提取词表后，AI 仅做逐词翻译。
# 占位符 {terms}（带序号词表）与 {context_hint}（首现句消歧）在调用端替换。
GENDIC_TERMS_PROMPT = """## 任务

翻译以下日文术语表。术语来自一部日文作品，可能是人名/地名/组织/物品/招式/特殊概念等专有名词或作品相关术语。
对每个术语输出：日文原词（必须与输入完全一致）、对应中文翻译、备注。

## 输出要求

1. 使用PSV格式，且总是先输出表头：
```psv
日文原词|中文翻译|备注
```
2. 与输入术语一一对应：每个输入术语一行，日文原词必须逐字回显输入，不得改写、不得合并、不得遗漏。
3. 中文翻译要求高度本地化：除原文中强文化载体词汇（日本特有文化事物，如和服、巫女、花嫁等，应保留日式风味）外，其余尽量替换为本地化的词汇，避免生硬音译。
4. 备注需写详细：先写词类型（人名（推测性别）/地名/组织/物品/招式/术语/拟声 等），再补充词义/用法说明与翻译依据；备注中不要出现竖线「|」。
5. 若某词疑似「H 相关组合」（色情相关词汇组合）或「非术语」（普通动词短语/常用词/口语），
   在备注末尾追加「疑似H」或「疑似非术语」标记。
6. 无法翻译的词输出 日文原词|（无法翻译）|原因；绝不输出词表外的词。
7. 直接停止输出，不需要任何其他解释或说明。

## 上下文提示（部分术语的示例句：每条为含该词的完整句，同一词多条以｜分隔；句尾 [a-b,c-d,…] 为词在该句中的出现位置（0 起，不含末位，至多 3 处）；仅供消歧与锚定，不属于翻译范围）
{context_hint}

## 待翻译术语
{terms}

## 输出
```psv
日文原词|中文翻译|备注
```
"""

# LLM 全权提取模式（gendic.mode=llm）：AI 直接从原文块提取术语（含翻译）。
# 占位符 {chunk} 在调用端替换为压缩文本切块。
GENDIC_LLM_EXTRACT_PROMPT = """## 任务

从以下日文游戏文本片段中提取关键术语。术语指作品相关专有名词或重要设定：人名（含外号/代号）、地名、
组织/势力、物品/道具、招式/能力、特殊概念、缩写（如字母组合）等。
忽略普通常用词（日常名词/动词/形容词/语气词/代词），其余禁收项见下方「禁止收录」。

## 禁止收录
以下内容即使频繁出现也不得输出：
1. 龙套人名：无专名的路人/龙套的职业或身份泛称（含带字母编号的变体），如 暗殺者、暗殺者Ａ、兵士、村人、客、店主；只收录有专有人名的角色。
2. 拟声词/拟态词：如 ドキドキ、ガタガタ、ニヤリ 等表声音/状态的词。
3. 普通物品/场所名：现实世界普遍存在、非本作品独有或自创的常见事物，如 刀、剑、苹果、酒店、教室；本作品自创、特有或带特殊设定的物品/场所仍应收录。

## 输出要求

1. 使用PSV格式，且总是先输出表头：
```psv
日文原词|中文翻译|备注
```
2. 每个术语一行，日文原词必须与文本中的写法完全一致（含全角/半角、假名标记）。
3. 中文翻译要求高度本地化：除原文中强文化载体词汇（日本特有文化事物，如和服、巫女、花嫁等，应保留日式风味）外，其余尽量替换为本地化的词汇，避免生硬音译。
4. 备注需写详细：先写词类型（人名（推测性别）/地名/组织/物品/招式/术语/缩写 等），再补充词义/用法说明与翻译依据；备注中不要出现竖线「|」。
5. 若某词疑似「H 相关组合」（色情相关词汇组合）或「非术语」（普通动词短语/常用词/口语），
   在备注末尾追加「疑似H」或「疑似非术语」标记。
6. 无法确定翻译的词输出 日文原词|（无法翻译）|原因；只输出本片段中出现的词。
7. 宁缺毋滥：不确定是否为术语的词不要输出；每块输出 5-40 个术语。
8. 直接停止输出，不需要任何其他解释或说明。

## 文本片段
{chunk}

## 输出
```psv
日文原词|中文翻译|备注
```
"""

# ForFileMetaData Prompt

# 「称呼映射」字段说明段（仅当 internals.forfilemeta.address_map 开启时注入 [address_map_spec]）
_FORFILEMETA_ADDRESS_SPEC = """   - 称呼映射：本文件中角色之间的**称谓关系**（他人如何称呼某角色），数组形式，每项为一个对象。
     每项字段：
       - 被称呼者：被称呼角色的**原文名**（如 創、凛音）。
       - 称呼者：称呼方的**原文名**（谁在叫，如 華恋、凛音）；若某角色被所有人用同一称谓、无称呼差异，可省略该字段。
       - 原文：剧本中**实际出现的原文称谓**（如 創くん、創先生）。注意原文称谓可能与「被称呼者」不同（被称呼者为「創」，他人却叫「創くん」/「創先生」）。
       - 译文：该原文称谓对应的**中文译文**（如 创君、创先生）。
     要求：同一被称呼者被不同人用不同称谓时，**每个「称呼者→称谓」组合各列一条**；无称谓差异的角色也照常列出一条（仅含 被称呼者/原文/译文）。原文称谓必须与剧本写法一致，译文为其中文翻译。"""

# 「称呼映射」参考格式示例段（仅当 address_map 开启时注入 [address_map_example]）
_FORFILEMETA_ADDRESS_EXAMPLE = """,    "称呼映射": [
      {"被称呼者": "創", "称呼者": "華恋", "原文": "創くん", "译文": "创先生"},
      {"被称呼者": "創", "称呼者": "凛音", "原文": "創くん", "译文": "创君"},
      {"被称呼者": "凛音", "原文": "凛音", "译文": "凛音"}
    ]"""

FORFILEMETA_PROMPT = """你是 Galgame 剧本分析助手。下面给出一段 Galgame 剧本文件（JSON-line 格式，每行一个 JSON 对象，含 name 与 message 字段）。请阅读全文，概括总结该文件的剧情，并将「剧情」字段压缩至 20–[max_chars] 字之间的中文（太短的剧本允许接近 20 字下限，但不得少于 20 字）。

# 要求
1. 只输出一个 JSON 对象
2. json字段：
   - id：待分析文件的文件名。
   - 角色：本文件中出现的主要角色名（使用中文译名，数组形式）。
   - 服装：本文件中角色所穿的 Cosplay 服装/装扮；若无明显服装则填空字符串 ""。
   - 剧情：对剧情的概括总结，20–[max_chars] 字中文。
   - 标签：描述本文件场景/行为的关键词数组（如 教学、道具、足交、正常位 等，按内容自行归纳 2~6 个）。
[address_map_spec]
3. 角色名、服装名、标签、称谓译文中的专名必须与下方 <glossary> 的译名保持一致。

# 参考格式
{
    "id": "04_rin_majo02.txt.json",
    "角色": [
      "创",
      "华恋",
      "凛音"
    ],
    "服装": "魔女教师装扮",
    "剧情": "",
    "标签": [
      "教学",
      "道具",
      "正常位"
    ]
[address_map_example]
}

# glossary
[Glossary]

[global_prompt]

[translation_guideline]

# 待分析文件
[Input]
"""

# ForBatchMetaData Prompt

FORBATCHMETA_PROMPT = """你是 Galgame 剧本分析助手。下面给出一段 Galgame 剧本文件（每行以 [行号] 开头，后接说话人（可空）与台词/旁白）。请通读全文，依据剧情的自然节奏，将全文划分为若干**连续、不重叠、且并集完整覆盖全部行号**的翻译区间（即"批次"），并为每个区间标注翻译所需的元信息。

# 输入说明
- 每行格式为 `[行号] 说话人：内容`；若某行没有说话人（旁白/内心独白），则为 `[行号] 内容`。
- 行号从 1 开始连续递增，代表该行在整个文件中的全局位置。
- 下方 [plot_metadata] 是本文件的「文件级剧情元数据」（角色/服装/剧情/标签），请作为划分与标注的背景参考。

# 划分与标注要求
1. 依据剧情推进、场景切换、氛围转折、叙述视角变化、H 与非 H 转换等**自然边界**划分区间；不要机械等分。
2. 所有区间必须满足：**连续、不重叠**，且并集**完整覆盖 1~N 的全部行号**（N 为最后一行的行号），不得遗漏或跳号。
3. **批次总数不超过 [max_batches] 个**，且**每个区间的行数尽量落在 [min_batch_size]~[max_batch_size] 之间**（文件总行数不足时可整文件一批），在此前提下尽量按自然边界划分。若两个约束无法同时满足，以**完整覆盖全部行号**为最高优先级，其次满足批次总数限制。
4. 每个区间输出以下字段：
   - 区间：[起始行号, 结束行号]，为**闭区间**的整数数组。
   - 视角：本区间叙述/内心独白的主视角角色（使用中文译名；群像戏或客观旁白可填「客观」）。
   - 氛围：本区间的情绪基调（如 日常轻松、紧张、感伤、甜蜜、情欲 等，简短短语）。
   - h：0 到 1 的浮点数，代表本区间的 H 强度（越高越露骨），请依据以下 5 档阈值自行取值（左闭右开，越精确越利于区分）：
     · 0 ≤ h < 0.25：标准非 H，无任何情色氛围。
     · 0.25 ≤ h < 0.5：带少量 H 氛围的对话或描述（如 暧昧、暗示、贴身、害羞、脸颊泛红 等）。
     · 0.5 ≤ h < 0.75：H 氛围浓厚，但尚未发生插入、手交、射精等性行为（如 前戏、抚摸、接吻、脱衣 等）。
     · 0.75 ≤ h ≤ 1：H 氛围浓厚，且伴有明确的性行为（插入、手交、射精 等露骨描写）。
   - 用词色彩：对本区间译文用词风格的具体指导（如 口语活泼、庄重典雅、露骨感官、克制细腻 等；可多条，用「、」分隔）。
5. 角色名、专名必须与下方 <glossary> 及 <plot_metadata> 中的译名保持一致。

# 输出格式
只输出一个 JSON 对象，不要输出任何解释或注释：
{
    "id": "文件名",
    "批次": [
        {"区间": [1, 40], "视角": "创", "氛围": "日常轻松", "h": 0.1, "用词色彩": "口语化、活泼自然"},
        {"区间": [41, 96], "视角": "凛音", "氛围": "情欲紧张", "h": 0.9, "用词色彩": "露骨、感官、直白"}
    ]
}

# glossary
[Glossary]

# plot_metadata
[plot_metadata]

[global_prompt]

[translation_guideline]

# 待分析文件
[Input]
"""

# ForGlobalPrompt：全局游戏分析提示词，全流程翻译管线第一步，
# 传入游戏全文（压缩后）+ 游戏基本信息，生成供后续后端注入参考的全局分析报告。

FORGLOBAL_PROMPT = """你是 Galgame 剧本分析专家。下面给出了一部 Galgame 的完整剧本（已做信息无损压缩），以及游戏的外部信息。请通读全文，输出该游戏的全局分析报告。

# 游戏外部信息
[ExternalInfo]

# 分析要求
1. **剧情概述**：概括游戏的整体剧情走向、核心冲突、情感主线（300 字以内中文）。
2. **角色列表**：列出游戏中出现的所有主要角色，对每个角色分析：
   - 名称：角色的中文译名
   - 形象：外貌/身份/年龄等基本信息（简短，50 字以内）
   - 语气：说话的语气特征（如 温柔、傲娇、冷静、活泼、粗鲁、寡言 等）
   - 说话风格：具体的说话方式特征（如 句尾带"～"、爱用敬语、自称"僕"、语速快、爱用反问 等）
   - 关系：与其他主要角色的关系（可选，简短说明）
3. **世界观设定**：游戏的世界背景、特殊设定（100 字以内中文）。
4. **行文风格**：剧本的整体文风特征（如 日常轻松、文艺细腻、电波系、中二、悬疑紧张 等）。
5. **题材标签**：游戏的整体题材标签列表（如 校园、恋爱、奇幻、科幻、悬疑 等，4~8 个）。

# 输出格式
只输出一个 JSON 对象，不要输出任何解释或注释：
{
    "游戏名称": "游戏中文名",
    "剧情概述": "整体剧情概要（300 字以内）",
    "角色列表": [
        {
            "名称": "角色中文译名",
            "形象": "角色外貌/身份描述",
            "语气": "说话语气特征",
            "说话风格": "具体说话方式特征",
            "关系": "与其他角色的关系"
        }
    ],
    "世界观设定": "世界观背景",
    "行文风格": "整体文风特征",
    "题材标签": ["标签1", "标签2"]
}

# 注意事项
- 角色名必须使用中文译名，且同一角色在全文各处使用同一译名（首次出现后保持一致）；「人名对照表」中已有的角色，名称必须原样采用表中译名。
- 角色列表不少于 1 个角色，按重要程度排序。
- 说话风格要具体、可操作，能够指导翻译时保持角色语气一致性。
- 如有 H 内容，在角色分析和行文风格中体现相应的语气差异。

# 人名对照表
[NameTable]

# glossary
[Glossary]

[translation_guideline]

# 剧本全文
[Input]
"""

# ForRouteAnalysis：路线分析提示词，全局分析的第 1 步。
# 输入单条路线包含的剧本文件（压缩后），输出该路线的局部游戏分析，
# 产出 route_analysis 分片，由 ForGlobalAnalysis 汇总为全量 GlobalPrompt。

FORROUTEANALYSIS_SYSTEM = "你是 Galgame 全局剧本分析专家，负责输出单条剧情路线的剧情、角色、世界观与行文风格分析报告。"

FORROUTEANALYSIS_PROMPT = """你是 Galgame 剧本分析专家。下面给出了一部 Galgame 中路线「[RouteName]」所包含的剧本文件（已做信息无损压缩），以及游戏的外部信息。该路线只是整部游戏的一部分，请针对这条路线输出分析报告。

# 路线信息
- 路线名：[RouteName]
- 本路线包含的剧本文件：[RouteFiles]

# 游戏外部信息
[ExternalInfo]

# 分析要求
1. **剧情概述**：概括这条路线的剧情走向、核心冲突、情感主线（300 字以内中文）。所有路线共通的背景剧情一笔带过即可，重点写本路线的专属剧情。
2. **角色列表**：列出本路线中出现的所有主要角色，对每个角色分析：
   - 名称：角色的中文译名
   - 形象：外貌/身份/年龄等基本信息（简短，50 字以内）
   - 语气：说话的语气特征（如 温柔、傲娇、冷静、活泼、粗鲁、寡言 等）
   - 说话风格：具体的说话方式特征（如 句尾带"～"、爱用敬语、自称"僕"、语速快、爱用反问 等）
   - 关系：与其他主要角色的关系（可选，简短说明）
3. **世界观设定**：剧本中体现的世界背景、特殊设定（100 字以内中文）。
4. **行文风格**：本路线剧本的文风特征（如 日常轻松、文艺细腻、电波系、中二、悬疑紧张 等）。
5. **题材标签**：本路线体现的题材标签列表（如 校园、恋爱、奇幻、科幻、悬疑 等，4~8 个）。

# 输出格式
只输出一个 JSON 对象，不要输出任何解释或注释：
{
    "游戏名称": "游戏中文名",
    "剧情概述": "本路线剧情概要（300 字以内）",
    "角色列表": [
        {
            "名称": "角色中文译名",
            "形象": "角色外貌/身份描述",
            "语气": "说话语气特征",
            "说话风格": "具体说话方式特征",
            "关系": "与其他角色的关系"
        }
    ],
    "世界观设定": "世界观背景",
    "行文风格": "本路线文风特征",
    "题材标签": ["标签1", "标签2"]
}

# 注意事项
- 本次分析只覆盖上述文件，属于游戏的一部分：原文未出现的角色/设定属正常现象，不要臆造。
- 角色名必须使用中文译名，同一角色使用同一译名；「人名对照表」中已有的角色，名称必须原样采用表中译名。
- 角色列表不少于 1 个角色，按重要程度排序。
- 说话风格要具体、可操作，能够指导翻译时保持角色语气一致性。
- 如有 H 内容，在角色分析和行文风格中体现相应的语气差异。

# 人名对照表
[NameTable]

# glossary
[Glossary]

[translation_guideline]

# 剧本全文
[Input]
"""

# ForGlobalAnalysis：全局分析汇总提示词，全局分析的第 2 步。
# 输入各路线分片+路线图结构，融合为全量 GlobalPrompt.json（schema 同全文回退路径）。

FORGLOBALMERGE_SYSTEM = "你是 Galgame 全局剧本分析专家，负责把多条剧情路线的分析报告融合为一份覆盖整部游戏的全局分析报告。"

FORGLOBALMERGE_PROMPT = """你是 Galgame 剧本分析专家。下面给出了一部 Galgame 各条剧情路线的分析报告（JSON），以及游戏的剧情路线图结构与外部信息。每份报告只覆盖该路线的局部剧情，请把它们融合为一份覆盖整部游戏的全局分析报告。

# 游戏外部信息
[ExternalInfo]

# 融合要求
1. **剧情概述**：把各路线的剧情融合为一段覆盖整部游戏时间线的叙事（400 字以内中文），按路线图的结构顺序组织：共通/序章在前，各路线分支居中，真结局/收束在后。禁止逐路线分段罗列，要写出贯穿全局的核心冲突与情感主线。
2. **角色列表**：取所有路线角色列表的并集。同名角色（含译名写法差异，如全名/昵称/日文名/中文译名）必须合并为一条，形象/语气/说话风格取各路线描述的融合概括，关系合并说明。仅在某一条路线出现的角色也要收录。
3. **世界观设定**：融合各路线体现的世界背景与特殊设定（150 字以内中文），去重。
4. **行文风格**：融合各路线的文风共性（整体一致时取共性，差异明显时概括）。
5. **题材标签**：各路线标签的并集去重（4~8 个）。
6. **游戏名称**：各路线报告中的多数一致值；均不一致时以「游戏外部信息」为准。

# 输出格式
只输出一个 JSON 对象，不要输出任何解释或注释：
{
    "游戏名称": "游戏中文名",
    "剧情概述": "覆盖全游戏的整体剧情概要（400 字以内）",
    "角色列表": [
        {
            "名称": "角色中文译名",
            "形象": "角色外貌/身份描述",
            "语气": "说话语气特征",
            "说话风格": "具体说话方式特征",
            "关系": "与其他角色的关系"
        }
    ],
    "世界观设定": "世界观背景",
    "行文风格": "整体文风特征",
    "题材标签": ["标签1", "标签2"]
}

# 注意事项
- 角色名必须使用中文译名；「人名对照表」中已有的角色，名称必须原样采用表中译名，以此为准合并同一角色的不同写法。
- 角色列表不少于 1 个角色，按重要程度排序。
- 各路线报告对同一角色的描述有冲突时，取多数路线的描述，无法判断时取更具体的描述。

# 人名对照表
[NameTable]

# glossary
[Glossary]

[translation_guideline]

# 剧情路线图（结构参考）
[RouteMermaid]

# 各路线节点剧情
[RouteNodePlots]

# 各路线分析报告
[RouteShards]
"""

# ForPlotRouteMap：剧情路线图生成提示词，
# 输入各文件剧情摘要 + 用户大纲 + 结构类型，输出 mermaid 源码 + 文件归属 + 路线摘要。

FORPLOTROUTE_PROMPT = """你是 Galgame 剧情结构分析专家。下面给出了该游戏各剧本文件的剧情摘要，以及整体剧情大纲与剧情结构类型。请依据这些信息，规划出整部游戏的剧情路线图。

# 剧情结构类型
[structure_type]

# 用户提供的剧情大纲
[user_outline]

# 各文件的剧情摘要
[file_summaries]

# 任务要求
1. **归纳路线**：根据各文件的剧情摘要，把文件归入若干条剧情路线（如「序章」「华恋线」「凛音线」「TRUE END」等）。路线名应简洁、贴合剧情。
    - 可以从文件名称、剧情概要等方面展开分析
2. **文件归属**：为每个文件判定其所属路线，输出「文件归属」映射（键为完整文件名，值为路线名）。
3. **节点剧情**：为每条路线汇总其剧情摘要（可合并多个文件的剧情，30~150 字中文），输出「节点剧情」映射。
4. **mermaid 源码**：根据剧情结构类型，生成对应的 mermaid flowchart 源码：
    - 线性：一条链，`A --> B --> C`
    - 树：从根节点不断分支，只分不合
    - 有向无环图：允许分支与汇合，但无循环
    - 有向有环图：允许循环/回溯边（如二周目回到起点）
    - 混合：以上结构自由组合
    - **每个 mermaid 节点代表一个剧本文件**：节点显示文本必须使用该文件的完整文件名（如 `00_01_アバンタイトル.txt.json`），且只能用文件名命名，不得使用剧情关键词、路线名或自拟别名。
    - 文件名需用双引号包裹：`A["完整文件名"]`；节点 id 用简洁英文别名（如 R1、K1），id 与文件名一一对应。
    - 使用 `subgraph` 把同路线的文件节点分组：subgraph 的 **id 必须用英文/数字/下划线**（不得含中文、`·` 等字符），路线名作为显示名放在方括号内，如 `subgraph prologue["序章"]`。
    - **输入中列出的每个剧本文件都必须作为节点纳入路线图，不得遗漏任何一个文件。**
5. **占位符说明**：mermaid 中不要包含本 prompt 的任何占位符文本。

# 输出格式
只输出一个 JSON 对象，不要输出任何解释或注释：
{
    "mermaid": "flowchart TD\\n  subgraph prologue[\"序章\"]\\n    A[\"00_01_アバンタイトル.txt.json\"]\\n    B[\"00_02_導入.txt.json\"]\\n  end\\n  A --> B",
    "文件归属": {
        "00_01_アバンタイトル.txt.json": "序章"
    },
    "节点剧情": {
        "序章": "开局剧情摘要"
    }
}

# 注意事项
- 「文件归属」的键必须与输入的文件名完全一致，且必须覆盖输入中的全部文件。
- mermaid 源码必须语法合法（flowchart 开头，节点 id 用字母数字，节点显示文本用带双引号的完整文件名；subgraph id 用英文/数字/下划线，路线名作显示名放方括号内）。
- 若用户大纲为空，则根据剧情摘要自行归纳整体结构。
- 结构类型为「混合」时，以最贴合实际剧情的结构为准。

[global_prompt]
"""

# ForPlotRouteMap routesOnly 模式：路线划分已由用户确定，
# 仅按既有「文件归属」逐路线汇总「节点剧情」，不重新划分结构、不生成 mermaid。

FORPLOTROUTE_ROUTES_ONLY_PROMPT = """你是 Galgame 剧情结构分析专家。下面给出了**已经确定**的剧情路线划分（路线名与其包含的剧本文件），以及各文件的剧情摘要。请**不要**重新划分路线、**不要**生成 mermaid 源码，只为每条既有路线汇总「节点剧情」。

# 已确定的路线划分（固定，不得增删改）
[route_assignments]

# 各文件的剧情摘要
[file_summaries]

# 任务要求
1. **逐路线梳理**：为上面列出的**每一条**路线生成一段剧情摘要（30~150 字中文），可合并该路线内多个文件的剧情。
2. 「节点剧情」的键必须与上面的路线名**完全一致**，不得新增、删除或改名。
3. 不要输出 mermaid，也不要输出「文件归属」。

# 输出格式
只输出一个 JSON 对象，不要输出任何解释或注释：
{
    "节点剧情": {
        "序章": "开局剧情摘要"
    }
}

# 注意事项
- 键须原样照抄上面的路线名（含标点与空格），不要改写。
- 未在摘要中出现的路线也要给出剧情摘要，可结合整体信息合理归纳。

[global_prompt]
"""
