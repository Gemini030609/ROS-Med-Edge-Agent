import argparse
import os

from utils.rag.knowledge_base import KnowledgeBase


def default_kb_dir() -> str:
    package_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    return os.path.join(package_root, 'knowledge_base')


def default_persist_dir() -> str:
    ros_home = os.environ.get('ROS_HOME', os.path.join(os.path.expanduser('~'), '.ros'))
    return os.path.join(ros_home, 'med_agent_runtime', 'rag_data', 'kb_index')


def main():
    parser = argparse.ArgumentParser(description='Run a simple Milvus Lite RAG demo over the local knowledge base.')
    parser.add_argument('--question', default='高血压怎么办', help='Question to retrieve context for.')
    parser.add_argument('--kb-dir', default=default_kb_dir(), help='Knowledge base directory.')
    parser.add_argument('--persist-dir', default=default_persist_dir(), help='Milvus Lite persistence directory.')
    parser.add_argument('--top-k', type=int, default=3, help='Number of chunks to retrieve.')
    args = parser.parse_args()

    kb = KnowledgeBase(
        kb_dir=args.kb_dir,
        persist_dir=args.persist_dir,
        top_k=args.top_k,
        logger=None,
    )
    kb.init()
    kb.build()

    context = kb.get_context_string(args.question, top_k=args.top_k)

    print(f'Question: {args.question}')
    print('Retrieved context:')
    print(context if context else '(no context found)')


if __name__ == '__main__':
    main()
