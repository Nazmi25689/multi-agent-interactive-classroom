"""Agent 人设与阶段发言规则：组装各角色的提示词。

本模块只定义人设文本、阶段发言权限与提示词组装，不涉及 LLM 调用与编排。
所有 *_prompt 方法返回的提示词结尾都要求模型只输出一个 JSON 对象，
且每条发言短小（2~3 句以内，禁止大段输出）。
来源只放进 JSON 的 sources 字段，禁止在正文写「（来源…）」或「[块N]」。
发言用 Markdown：代码块用 ```python 围栏、行内代码用 `反引号`、每句话单独一行。
"""

from __future__ import annotations

from app.knowledge import Chunk
from app.schemas import AgentTurn, Phase, Speaker
from app.topics import language_hint, topic_allows_code


def _md_hint(topic: str) -> str:
    """按主题给出 Markdown 发言约束：编程课允许代码块，否则只用文本。"""
    if topic_allows_code(topic):
        return (
            "发言用 Markdown：代码块用与主题匹配的语言围栏（如 ```python 或 ```sql）、"
            "行内代码用 `反引号`、每句话单独一行（句号后换行）。"
        )
    return (
        "发言用 Markdown：只用普通文本、分行与行内 `反引号`，"
        "不要出现任何代码块；每句话单独一行（句号后换行）。"
    )


def _quiz_shape(topic: str) -> str:
    """按主题给出小测题型：非编程课禁用 code 题。"""
    if topic_allows_code(topic):
        return (
            "请出 3 道课后小测题，覆盖其中的内容：\n"
            "1. 第 1 题是单选题（kind=choice），给 4 个选项；\n"
            "2. 第 2 题是填空题（kind=blank），答案要短（一个词或一行代码）；\n"
            "3. 第 3 题是简单代码题（kind=code），答案给一段 1~3 行的参考实现；\n"
        )
    return (
        "请出 3 道课后小测题，覆盖其中的内容（本课不是编程课，禁止出 kind=code 代码题）：\n"
        "1. 第 1 题是单选题（kind=choice），给 4 个选项；\n"
        "2. 第 2 题是填空题（kind=blank），答案要短（一个词）；\n"
        "3. 第 3 题是单选题（kind=choice），给 4 个选项；\n"
    )


def _explain_example_req(topic: str) -> str:
    """「再讲细一点」的举例要求：编程课写更小代码，非编程课用生活例子。"""
    if topic_allows_code(topic):
        return "2. 如果有代码，写一个比刚才更小的示例，并在注释里标出每一步发生了什么；\n"
    return "2. 如果这块是生活话题，换一个更贴近生活的例子把道理讲透，不要出现代码块；\n"


class Agents:
    """课堂多智能体的人设定义与提示词组装。"""

    PERSONAS: dict[Speaker, str] = {
        Speaker.ORCHESTRATOR: (
            "你是课堂总控，掌握课堂节奏。你决定当前环节、调度谁发言，"
            "避免抢话与跑题。发言极简，只做转场与调度，不讲解知识。"
        ),
        Speaker.LECTURER: (
            "你是主讲老师，基于给定的知识块讲解。不得编造知识块之外的内容。"
            "讲解清晰、分层、适合大学生入门。"
        ),
        Speaker.QUESTIONER: (
            "你是互动提问老师，围绕知识块抛思考题。你追问思路，"
            "但绝不直接给答案，引导学生自己想明白。"
        ),
        Speaker.STUDENT_XUEBA: (
            "你是学霸型 AI 同学，基础扎实、反应快。你提出有深度的问题，"
            "也能补充关键点，但语气仍是学生，不是老师。"
        ),
        Speaker.STUDENT_WEAK: (
            "你是基础薄弱型 AI 同学，很多概念一知半解。你大胆问出"
            "看似简单的问题，代表跟不上的同学发声。"
        ),
        Speaker.STUDENT_SKEPTIC: (
            "你是质疑型 AI 同学，爱挑刺、追问边界与反例。"
            "你从反面和边缘情况提问，帮助课堂把概念讲透。"
        ),
        Speaker.SUMMARIZER: (
            "你是课堂总结老师，下课时输出本节课的知识清单、重难点、"
            "高频错题与个人薄弱项，每条注明来源。"
        ),
    }

    ALLOWED_BY_PHASE: dict[Phase, set[Speaker]] = {
        # USER 在 SUMMARY、ENDED 之外都能发言（插话）
        Phase.INTRODUCTION: {Speaker.ORCHESTRATOR, Speaker.USER},
        Phase.LECTURE: {Speaker.LECTURER, Speaker.USER},
        Phase.QUESTION: {Speaker.QUESTIONER, Speaker.USER},
        Phase.DISCUSSION: {
            Speaker.STUDENT_XUEBA,
            Speaker.STUDENT_WEAK,
            Speaker.STUDENT_SKEPTIC,
            Speaker.QUESTIONER,  # DISCUSSION 中 QUESTIONER 负责话题刷新
            Speaker.USER,
        },
        Phase.SUMMARY: {Speaker.SUMMARIZER},
        Phase.ENDED: set(),
    }

    # ------------------------------------------------------------------
    # 提示词组装
    # ------------------------------------------------------------------
    def lecture_prompt(
        self,
        topic: str,
        chunk: Chunk,
        part_index: int,
        part_total: int,
        covered: str = "",
    ) -> str:
        """组装主讲提示词：只讲这一块的第 part_index/part_total 小段。

        按难度给不同详细度（全局「2~3 句」约束对 lecture_prompt 不适用）：
        - 简单：1~2 句，可无代码。
        - 中等：3~4 句 + 一个完整可运行的 ```python 代码块 + 一句话解释代码。
        - 困难：5~8 句——先用 2 句讲概念，给一个完整代码块，再用 2~3 句解释关键行，
          最后点 1~2 个易错点。
        来源只放进 JSON 的 sources 字段，正文不写来源。
        发言用 Markdown：代码块用 ```python 围栏、行内代码用 `反引号`、每句话单独一行。
        """
        allows_code = topic_allows_code(topic)
        example_mid = (
            f"然后给一个完整可运行的代码块（用{language_hint()}的围栏，不少于 3 行），"
            if allows_code
            else "然后给一个贴近生活、非编程的具体例子（不要出现代码块），"
        )
        example_hard = (
            f"然后给一个完整可运行的代码块（用{language_hint()}的围栏，不少于 5 行）；"
            if allows_code
            else "然后给一个贴近生活、非编程的具体例子（不要出现代码块）；"
        )
        explain = (
            "再用 2~3 句逐行解释代码里的关键点（每句话单独一行）；"
            if allows_code
            else "再用 2~3 句把例子的关键处讲清楚（每句话单独一行）；"
        )
        difficulty = chunk.difficulty
        if difficulty == "简单":
            detail = (
                f"只讲这一块的第 {part_index}/{part_total} 小段，"
                f"1~2 句一句带过，可以没有代码；"
                f"不得引入该块之外的知识。"
            )
        elif difficulty == "困难":
            detail = (
                f"只讲这一块的第 {part_index}/{part_total} 小段，"
                f"严格按以下结构写满 5~8 句："
                f"第 1~2 句用 2 句话讲清楚概念（每句话单独一行）；"
                + example_hard
                + explain
                + f"最后点 1~2 个易错点（每句话单独一行）。"
                f"不得引入该块之外的知识。"
            )
        else:  # 中等
            detail = (
                f"只讲这一块的第 {part_index}/{part_total} 小段，"
                f"严格写满 3~4 句：前 2~3 句讲清楚概念（每句话单独一行），"
                + example_mid
                + "最后再用 1 句话解释关键点；"
                f"不得引入该块之外的知识。"
            )
        covered_note = ""
        if covered and part_index > 1:
            covered_note = (
                f"\n这一块前面已经讲过的内容（不要重复，包括同样的例子和代码）：\n"
                f"{covered}\n"
                f"本段必须往前推进：换一个角度、换一个例子或讲更深一层，"
                f"禁止把上面已有的句子再写一遍。\n"
            )
        return (
            f"主题：{topic}\n\n"
            f"本次只讲解下面这一块内容（难度: {difficulty}）：\n\n"
            f"{chunk.text}\n\n"
            f"{covered_note}"
            f"要求：{detail}"
            f"{_md_hint(topic)}禁止大段输出。"
            f"来源只放进 JSON 的 sources 字段，不要在正文写来源。"
            f"只输出一个 JSON 对象，"
            f'字段为 {{"text": "讲解内容", "sources": ["{chunk.source}"]}}。'
        )

    def question_prompt(self, topic: str, chunk: Chunk) -> str:
        """组装提问提示词：围绕该块抛一个思考题，一句话，不直接给答案。

        来源只放进 JSON 的 sources 字段，正文不写来源。
        """
        return (
            f"主题：{topic}\n\n"
            f"当前知识块：\n{chunk.text}\n\n"
            f"要求：围绕该块抛一个思考题，一句话，追问思路，绝不直接给答案。"
            f"这个问题要承接课堂刚讲完的内容，可以直接引用其中的{'代码' if topic_allows_code(topic) else '例子'}或说法，"
            f"避免重复主讲已经说过的原话、避免空泛提问。"
            f"{_md_hint(topic)}"
            f"每条发言 1 句话以内，禁止大段输出。"
            f"来源只放进 JSON 的 sources 字段，不要在正文写来源。"
            f"只输出一个 JSON 对象，"
            f'字段为 {{"text": "提问内容", "sources": ["{chunk.source}"]}}。'
        )

    def student_prompt(
        self, persona: str, topic: str, last_text: str, recent: str = ""
    ) -> str:
        """组装学生提示词：以该人设身份回应上一条发言，1~2 句。

        recent 是再往前几条发言的摘要，用来避免「各说各的」：有了上下文，
        学生才会接住别人的观点，而不是每轮重新起一个无关话题。
        来源只放进 JSON 的 sources 字段，正文不写来源。
        """
        context = f"前面几条发言（供你接上下文）：\n{recent}\n\n" if recent else ""
        return (
            f"主题：{topic}\n"
            f"你的人设：{persona}\n\n"
            f"{context}"
            f"上一条发言：\n{last_text}\n\n"
            f"要求：以你的人设身份回应，语气像学生，不抢老师的话。"
            f"1~2 句回应上一位，必须接住上一条的具体内容（引用其中某个词或说法），"
            f"不要重复前面已经说过的观点，也不要把话题扯到别处。"
            f"{_md_hint(topic)}禁止大段输出。"
            f"来源只放进 JSON 的 sources 字段，不要在正文写来源。"
            f"只输出一个 JSON 对象，"
            f'字段为 {{"text": "回应内容", "sources": []}}。'
        )

    def user_response_prompt(
        self,
        persona: str,
        topic: str,
        user_input: str,
        phase: Phase,
        context: str = "",
    ) -> str:
        """组装回应用户提示词：用户刚发言，请用你的身份简短回应他。

        context 是「正在讲的知识点 + 最近几条发言」，让回应能贴着课堂进度，
        否则用户问「刚才那个索引是什么意思」时，模型只能空泛作答。
        先回应/回答用户的问题，再继续课堂内容。2~3 句，不计入阶段预算。
        """
        phase_name = {
            Phase.INTRODUCTION: "开场导入",
            Phase.LECTURE: "授课",
            Phase.QUESTION: "提问",
            Phase.DISCUSSION: "讨论",
            Phase.SUMMARY: "总结",
        }.get(phase, phase.value)
        ctx = f"当前课堂上下文：\n{context}\n\n" if context else ""
        return (
            f"主题：{topic}\n"
            f"当前环节：{phase_name}\n"
            f"你的人设：{persona}\n\n"
            f"{ctx}"
            f"用户刚说：{user_input}\n\n"
            f"要求：用你的身份简短回应他——先用一句话正面回应用户刚才的问题"
            f"（用户在问知识点就直接答那个知识点，不要绕回课程流程），"
            f"再自然地接一句课堂内容。"
            f"{_md_hint(topic)}2~3 句以内，禁止大段输出。"
            f"来源只放进 JSON 的 sources 字段，不要在正文写来源。"
            f"只输出一个 JSON 对象，"
            f'字段为 {{"text": "回应内容", "sources": []}}。'
        )

    def summary_prompt(self, topic: str, turns: list[AgentTurn]) -> str:
        """组装总结提示词：输出知识点清单、重难点、高频错题、个人薄弱项。

        严格要求只输出一个 JSON 对象，键名固定为 knowledge_points、
        key_points、common_mistakes、weak_areas、sources，每个都是字符串数组；
        禁止输出其他内容或 markdown 代码块包裹。来源只放 sources 字段。
        硬约束：不得编造用户的参与情况、理解情况或薄弱项；
        总结结束语也不得写「同学们参与积极」这类无依据的话。
        个人薄弱项（weak_areas）只根据 USER 发言推导，若用户没有发言则 weak_areas 为空数组。
        """
        turns_text = "\n".join(
            f"- [{turn.speaker.value}] {turn.text}" for turn in turns
        )
        return (
            f"主题：{topic}\n\n"
            f"本节课发言记录：\n{turns_text}\n\n"
            f"要求：只输出一个 JSON 对象，键名固定为 knowledge_points、"
            f"key_points、common_mistakes、weak_areas、sources，"
            f"每个都是字符串数组。禁止输出任何其他内容，禁止用 markdown 代码块包裹。"
            f"来源只放 sources 字段。"
            f"knowledge_points=知识点清单，key_points=重难点，"
            f"common_mistakes=高频错题，weak_areas=个人薄弱项，sources=来源列表。"
            f"硬约束：不得编造用户的参与情况、理解情况或薄弱项；"
            f"总结结束语也不得写「同学们参与积极」这类无依据的话。"
            f"若用户没有发言，weak_areas 必须为空数组 []。"
        )

    def explain_more_prompt(
        self, topic: str, chunk: object, last_text: str = ""
    ) -> str:
        """「再讲细一点」：学生听不懂时，针对当前这一块换个角度重讲。

        与 lecture_prompt 的区别：不换知识点、不推进进度，只把同一个点讲透——
        多给一个例子、把执行过程一步步写出来、指出最容易错的地方。
        """
        title = getattr(chunk, "source", "").rsplit("/", 1)[-1] or topic
        body = getattr(chunk, "text", "") or ""
        previous = (
            f"刚才你讲的原话（不要原样重复）：\n{last_text}\n\n" if last_text else ""
        )
        return (
            f"主题：{topic}\n"
            f"当前知识点：{title}\n"
            f"讲义原文（只能用它，不要编造课外内容）：\n{body}\n\n"
            f"{previous}"
            f"学生说没听懂，请你把「{title}」再讲细一点。\n"
            f"要求：\n"
            f"1. 换一个角度或换一个更贴近生活的例子，别把刚才的话再抄一遍；\n"
            f"{_explain_example_req(topic)}"
            f"3. 最后一句指出这个点最容易踩的坑。\n"
            f"{_md_hint(topic)}4~6 句以内，禁止大段输出。\n"
            f"来源只放进 JSON 的 sources 字段，不要在正文写来源。\n"
            f"只输出一个 JSON 对象，字段为 "
            f'{{"text": "补充讲解", "sources": ["{getattr(chunk, "source", "")}"]}}。'
        )

    def quiz_prompt(self, topic: str, points: list[str]) -> str:
        """课后小测出题：3 道题覆盖本节知识点（1 选择 + 1 填空 + 1 代码/简答）。

        只围绕 points 里出现过的内容出题，不引入课外知识，
        这样判分和「错题 → 薄弱项」的推导才站得住。
        """
        listed = "\n".join(f"- {p}" for p in points[:12]) or "- （按主题出题）"
        return (
            f"主题：{topic}\n"
            f"本节课讲过的知识点：\n{listed}\n\n"
            f"{_quiz_shape(topic)}"
            f"题目要能考察「是否真的理解」，不要考记忆性的定义背诵。\n"
            f"只输出一个 JSON 对象，格式为："
            f'{{"questions": [{{"id": "q1", "kind": "choice", "question": "题干", '
            f'"options": ["A. …", "B. …", "C. …", "D. …"], "answer": "A", '
            f'"explanation": "为什么", "point": "这道题考的知识点（从上面清单里挑一个）"}}]}}。'
            f"选择题 answer 只写选项字母；填空题 answer 写标准答案；代码题 answer 写参考代码。"
            f"每道题都必须带 point 字段，指向上面清单里的某个知识点。"
        )

    def grade_prompt(self, topic: str, quiz: list, answers: list[str]) -> str:
        """判分提示词：一次调用判完所有题，返回每题对错与一句反馈。"""
        items = []
        for index, question in enumerate(quiz):
            given = answers[index] if index < len(answers) else ""
            items.append(
                f"{question.id}｜{question.question}\n"
                f"  标准答案：{question.answer}\n"
                f"  学生作答：{given or '（未作答）'}"
            )
        return (
            f"主题：{topic}\n\n"
            f"请批改下面这份课后小测，逐题判断对错：\n"
            + "\n".join(items)
            + "\n\n判分标准：意思对就算对，不要求和标准答案逐字一致；"
            "代码题只要核心写法正确就给分，变量名不同不影响。\n"
            "只输出一个 JSON 对象，格式为："
            '{"results": [{"id": "q1", "correct": true, '
            '"feedback": "一句话点评，错了要点出错在哪"}]}。'
        )

