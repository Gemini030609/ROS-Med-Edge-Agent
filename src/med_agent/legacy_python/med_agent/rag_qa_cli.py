import argparse
import os
from typing import Optional

from utils.large_model_interface import ModelInterface
from utils.rag.knowledge_base import KnowledgeBase


def default_kb_dir() -> str:
    package_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    return os.path.join(package_root, 'knowledge_base')


def default_persist_dir() -> str:
    ros_home = os.environ.get('ROS_HOME', os.path.join(os.path.expanduser('~'), '.ros'))
    return os.path.join(ros_home, 'med_agent_runtime', 'rag_data', 'kb_index')


def build_system_prompt(base_prompt: str, rag_context: str) -> str:
    sections = [base_prompt or '你是一个专业的医疗智能助手。']
    sections.append('你需要优先依据本地知识库内容回答用户问题。')
    sections.append('如果知识库中没有明确依据，请直接说明不确定，并给出稳妥、可执行的建议。')
    if rag_context:
        sections.append(f'【本地知识库检索结果】\n{rag_context}')
    return '\n\n'.join(sections)


def answer_question(question: str, kb: KnowledgeBase, model_client: Optional[ModelInterface], top_k: int, context_only: bool) -> str:
    rag_context = kb.get_context_string(question, top_k=top_k)
    if context_only or model_client is None:
        return rag_context

    messages = [
        {'role': 'system', 'content': build_system_prompt('', rag_context)},
        {'role': 'user', 'content': question},
    ]
    response = model_client.chat_completion(messages)
    if response:
        return response

    if rag_context:
        return f'LLM 当前没有返回结果，以下是检索到的知识库上下文：\n\n{rag_context}'
    return 'LLM 当前没有返回结果，且本地知识库没有检索到相关内容。'


def main():
    parser = argparse.ArgumentParser(description='Ask a question with Milvus Lite RAG over the local medical knowledge base.')
    parser.add_argument('--question', default='', help='Question to ask. Leave empty for interactive mode.')
    parser.add_argument('--kb-dir', default=default_kb_dir(), help='Knowledge base directory.')
    parser.add_argument('--persist-dir', default=default_persist_dir(), help='Milvus Lite persistence directory.')
    parser.add_argument('--top-k', type=int, default=3, help='Number of chunks to retrieve.')
    parser.add_argument('--context-only', action='store_true', help='Only print retrieved context and skip LLM generation.')
    args = parser.parse_args()

    kb = KnowledgeBase(
        kb_dir=args.kb_dir,
        persist_dir=args.persist_dir,
        top_k=args.top_k,
        logger=None,
    )
    kb.init()
    kb.build()

    model_client = None if args.context_only else ModelInterface(logger=None)
    if model_client is not None:
        model_client.init_llm()
        model_client.init_language('zh')
        model_client.init_messages()

    def run_once(question_text: str):
        question_text = question_text.strip()
        if not question_text:
            return False
        output = answer_question(
            question=question_text,
            kb=kb,
            model_client=model_client,
            top_k=args.top_k,
            context_only=args.context_only,
        )
        print(f'问题: {question_text}')
        if args.context_only:
            print('检索上下文:')
            print(output if output else '(未检索到相关内容)')
        else:
            print('回答:')
            print(output)
        print()
        return True

    if args.question.strip():
        run_once(args.question)
        return

    print('进入 Milvus Lite RAG 问答模式，输入空行或 exit 退出。')
    while True:
        try:
            question_text = input('> ')
        except EOFError:
            break
        if not question_text.strip() or question_text.strip().lower() in {'exit', 'quit'}:
            break
        run_once(question_text)


if __name__ == '__main__':
    main()
