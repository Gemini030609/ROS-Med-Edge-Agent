#!/usr/bin/env python3
"""
系统性能测试脚本
测试各模块的响应时间和资源使用情况
"""

import time
import psutil
import sys
import os
from datetime import datetime

# 直接导入本地模块
from utils.health_analysis import HealthAnalysisEngine
from utils.rag.knowledge_base import KnowledgeBase
from utils.large_model_interface import ModelInterface

class PerformanceTester:
    def __init__(self):
        self.results = []
        self.start_time = 0
        self.start_memory = 0
    
    def start(self):
        self.start_time = time.time()
        self.start_memory = psutil.Process().memory_info().rss / 1024 / 1024  # MB
    
    def stop(self, test_name):
        end_time = time.time()
        end_memory = psutil.Process().memory_info().rss / 1024 / 1024  # MB
        
        duration = (end_time - self.start_time) * 1000  # ms
        memory_diff = end_memory - self.start_memory
        
        result = {
            'test': test_name,
            'duration_ms': round(duration, 2),
            'memory_mb': round(memory_diff, 2),
            'timestamp': datetime.now().isoformat()
        }
        
        self.results.append(result)
        print(f"✓ {test_name}: {duration:.2f}ms, +{memory_diff:.2f}MB")
        return result
    
    def run_health_analysis_test(self):
        print("\n=== 健康分析模块测试 ===")
        engine = HealthAnalysisEngine()
        
        test_cases = [
            '血压140 90',
            '空腹血糖6.5',
            '昨晚睡了7个小时',
            '我的体重70公斤',
            '心率85',
            '今天跑步30分钟',
        ]
        
        for test_input in test_cases:
            self.start()
            parsed = engine.parse_text(test_input)
            if parsed.get('type'):
                engine.analyze(parsed['type'], parsed['data'])
            self.stop(f"健康分析: {test_input}")
    
    def run_rag_test(self):
        print("\n=== RAG知识库测试 ===")
        kb_dir = os.path.join(os.path.dirname(__file__), '..', 'knowledge_base')
        persist_dir = os.path.join('/tmp', 'med_agent_test', 'rag_data', 'kb_index')
        
        kb = KnowledgeBase(
            kb_dir=kb_dir,
            persist_dir=persist_dir,
            top_k=3
        )
        
        self.start()
        kb.init()
        self.stop("RAG初始化")
        
        self.start()
        kb.build()
        self.stop("RAG构建索引")
        
        test_queries = [
            '高血压怎么办',
            '糖尿病饮食',
            '如何改善睡眠',
            '运动建议',
        ]
        
        for query in test_queries:
            self.start()
            results = kb.search(query, top_k=3)
            self.stop(f"RAG检索: {query}")
    
    def run_llm_test(self):
        print("\n=== LLM生成测试 ===")
        # 直接导入本地模块
        from utils.large_model_interface import ModelInterface
        
        model_client = ModelInterface()
        
        self.start()
        # 实际初始化LLM
        model_client.init_llm()
        self.stop("LLM初始化")
        
        test_prompts = [
            '请简单介绍一下高血压的危害',
            '我今天血压135/85，需要注意什么',
            '糖尿病患者的饮食建议',
        ]
        
        for prompt in test_prompts:
            self.start()
            messages = [{'role': 'user', 'content': prompt}]
            try:
                # 实际调用LLM
                response = model_client.chat_completion(messages)
                if response:
                    print(f"  响应: {response[:50]}...")
                else:
                    print(f"  响应: None (模型返回空)")
            except Exception as e:
                response = f"错误: {e}"
                print(f"  错误: {e}")
            self.stop(f"LLM生成: {prompt[:20]}...")
    
    def run_integration_test(self):
        print("\n=== 集成测试 ===")
        # 直接导入本地模块
        from utils.health_analysis import HealthAnalysisEngine
        from utils.large_model_interface import ModelInterface
        
        engine = HealthAnalysisEngine()
        model_client = ModelInterface()
        # 实际初始化LLM
        model_client.init_llm()
        
        test_cases = [
            '我血压140 90，需要注意什么',
            '我空腹血糖6.5，应该怎么办',
            '我昨晚只睡了5个小时，感觉很累',
        ]
        
        for test_input in test_cases:
            self.start()
            # 解析健康数据
            parsed = engine.parse_text(test_input)
            analysis_result = None
            if parsed.get('type'):
                analysis_result = engine.analyze(parsed['type'], parsed['data'])
            
            # 生成回答
            if analysis_result:
                prompt = f"用户说：{test_input}\n健康分析结果：{engine.format_result(analysis_result)}\n请给出建议"
            else:
                prompt = f"用户说：{test_input}\n请给出建议"
            
            messages = [{'role': 'user', 'content': prompt}]
            try:
                # 实际调用LLM
                response = model_client.chat_completion(messages)
                if response:
                    print(f"  响应: {response[:50]}...")
                else:
                    print(f"  响应: None (模型返回空)")
            except Exception as e:
                response = f"错误: {e}"
                print(f"  错误: {e}")
            self.stop(f"集成测试: {test_input}")
    
    def generate_report(self):
        print("\n=== 性能测试报告 ===")
        print("=" * 60)
        
        total_duration = sum(r['duration_ms'] for r in self.results)
        max_duration = max(r['duration_ms'] for r in self.results)
        avg_duration = total_duration / len(self.results)
        
        print(f"测试总数: {len(self.results)}")
        print(f"总耗时: {total_duration:.2f}ms")
        print(f"平均耗时: {avg_duration:.2f}ms")
        print(f"最长耗时: {max_duration:.2f}ms")
        
        print("\n详细结果:")
        print("-" * 60)
        for result in self.results:
            print(f"{result['test']}: {result['duration_ms']}ms, +{result['memory_mb']}MB")
        
        print("\n系统信息:")
        print(f"Python版本: {sys.version}")
        print(f"CPU核心数: {psutil.cpu_count()}")
        print(f"总内存: {psutil.virtual_memory().total / 1024 / 1024 / 1024:.2f}GB")
        print(f"可用内存: {psutil.virtual_memory().available / 1024 / 1024 / 1024:.2f}GB")
        
        # 保存结果
        report_file = os.path.join('/tmp', 'med_agent_test', 'performance_report.json')
        os.makedirs(os.path.dirname(report_file), exist_ok=True)
        
        with open(report_file, 'w', encoding='utf-8') as f:
            json.dump({
                'summary': {
                    'total_tests': len(self.results),
                    'total_duration_ms': total_duration,
                    'avg_duration_ms': avg_duration,
                    'max_duration_ms': max_duration,
                    'timestamp': datetime.now().isoformat()
                },
                'details': self.results
            }, f, ensure_ascii=False, indent=2)
        
        print(f"\n报告已保存到: {report_file}")

if __name__ == '__main__':
    import json
    
    tester = PerformanceTester()
    
    print("开始性能测试...")
    tester.run_health_analysis_test()
    tester.run_rag_test()
    # 现在可以测试LLM了
    tester.run_llm_test()
    # 现在可以测试集成测试了
    tester.run_integration_test()
    tester.generate_report()
    print("\n性能测试完成！")
