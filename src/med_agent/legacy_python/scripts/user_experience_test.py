#!/usr/bin/env python3
"""
用户体验优化脚本
提供语音交互测试和用户反馈收集
"""

import os
import sys
import time
from datetime import datetime

# 添加项目路径
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

class UserExperienceTester:
    def __init__(self):
        self.feedback_file = os.path.join(os.path.expanduser('~'), '.ros', 'med_agent_runtime', 'user_feedback.jsonl')
        os.makedirs(os.path.dirname(self.feedback_file), exist_ok=True)
    
    def test_voice_interaction(self):
        print("\n=== 语音交互测试 ===")
        print("请测试以下语音指令，评估系统响应是否准确：")
        
        test_commands = [
            '你好，我叫张三',
            '我今年60岁，男',
            '我有高血压',
            '血压140 90',
            '空腹血糖6.5',
            '昨晚睡了7个小时',
            '今天跑步30分钟',
            '提醒我明天早上测血压',
            '查看提醒列表',
            '生成周报',
        ]
        
        print("\n测试指令列表:")
        for i, cmd in enumerate(test_commands, 1):
            print(f"{i}. {cmd}")
        
        print("\n请按照上述指令依次测试系统响应")
        print("测试完成后按回车继续...")
        input()
    
    def collect_feedback(self):
        print("\n=== 用户反馈收集 ===")
        feedback = {
            'timestamp': datetime.now().isoformat(),
            'voice_recognition': 0,
            'response_accuracy': 0,
            'response_speed': 0,
            'usability': 0,
            'overall_satisfaction': 0,
            'comments': '',
            'suggestions': '',
        }
        
        print("请对以下方面进行评分（1-5分，5分最好）：")
        
        categories = [
            ('voice_recognition', '语音识别准确性'),
            ('response_accuracy', '系统回答准确性'),
            ('response_speed', '系统响应速度'),
            ('usability', '使用便捷性'),
            ('overall_satisfaction', '整体满意度'),
        ]
        
        for key, label in categories:
            while True:
                try:
                    score = int(input(f"{label}: "))
                    if 1 <= score <= 5:
                        feedback[key] = score
                        break
                    print("请输入1-5之间的数字")
                except ValueError:
                    print("请输入有效的数字")
        
        feedback['comments'] = input("请输入您的使用感受：")
        feedback['suggestions'] = input("请输入您的改进建议：")
        
        # 保存反馈
        with open(self.feedback_file, 'a', encoding='utf-8') as f:
            import json
            f.write(json.dumps(feedback, ensure_ascii=False) + '\n')
        
        print(f"\n反馈已保存到: {self.feedback_file}")
        return feedback
    
    def analyze_feedback(self):
        print("\n=== 反馈分析 ===")
        if not os.path.exists(self.feedback_file):
            print("暂无反馈数据")
            return
        
        feedbacks = []
        with open(self.feedback_file, 'r', encoding='utf-8') as f:
            import json
            for line in f:
                line = line.strip()
                if line:
                    try:
                        feedbacks.append(json.loads(line))
                    except Exception:
                        pass
        
        if not feedbacks:
            print("暂无有效反馈数据")
            return
        
        print(f"总反馈数: {len(feedbacks)}")
        
        # 计算平均分
        categories = ['voice_recognition', 'response_accuracy', 'response_speed', 'usability', 'overall_satisfaction']
        avg_scores = {}
        for cat in categories:
            scores = [f.get(cat, 0) for f in feedbacks]
            avg = sum(scores) / len(scores)
            avg_scores[cat] = round(avg, 2)
        
        print("\n平均评分:")
        print("- 语音识别: {:.2f}".format(avg_scores['voice_recognition']))
        print("- 回答准确性: {:.2f}".format(avg_scores['response_accuracy']))
        print("- 响应速度: {:.2f}".format(avg_scores['response_speed']))
        print("- 使用便捷性: {:.2f}".format(avg_scores['usability']))
        print("- 整体满意度: {:.2f}".format(avg_scores['overall_satisfaction']))
        
        # 显示最近的评论和建议
        print("\n最近的反馈:")
        for i, feedback in enumerate(feedbacks[-3:], 1):
            print(f"\n反馈 {i}:")
            print(f"时间: {feedback.get('timestamp', '')}")
            if feedback.get('comments'):
                print(f"感受: {feedback.get('comments')}")
            if feedback.get('suggestions'):
                print(f"建议: {feedback.get('suggestions')}")
    
    def run(self):
        print("====================================")
        print("      个人健康智能体 - 用户体验测试")
        print("====================================")
        
        while True:
            print("\n请选择测试选项:")
            print("1. 语音交互测试")
            print("2. 收集用户反馈")
            print("3. 分析反馈数据")
            print("4. 退出")
            
            choice = input("请输入编号: ")
            
            if choice == '1':
                self.test_voice_interaction()
            elif choice == '2':
                self.collect_feedback()
            elif choice == '3':
                self.analyze_feedback()
            elif choice == '4':
                break
            else:
                print("请输入有效的编号")

if __name__ == '__main__':
    tester = UserExperienceTester()
    tester.run()
