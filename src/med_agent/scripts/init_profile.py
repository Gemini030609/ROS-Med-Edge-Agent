#!/usr/bin/env python3
"""
用户画像初始化脚本
帮助用户填写基本健康信息，建立个人健康档案
"""

import json
import os
from datetime import datetime

class ProfileInitializer:
    def __init__(self):
        self.profile_file = os.path.join(os.path.expanduser('~'), '.ros', 'med_agent_runtime', 'long_memory', 'profiles', 'user_profile.json')
        os.makedirs(os.path.dirname(self.profile_file), exist_ok=True)
        
    def load_profile(self):
        if os.path.exists(self.profile_file):
            try:
                with open(self.profile_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception:
                pass
        return self._create_default_profile()
    
    def _create_default_profile(self):
        return {
            'name': '',
            'age': None,
            'gender': '',
            'preferred_language': 'zh',
            'response_style': '简洁',
            'likes': [],
            'dislikes': [],
            'health_conditions': [],
            'allergies': [],
            'goals': [],
            'habit_patterns': {
                'diet': '',
                'exercise': '',
                'sleep': '',
                'smoking': '未知',
                'alcohol': '未知',
            },
            'updated_at': datetime.now().isoformat(timespec='seconds'),
        }
    
    def save_profile(self, profile):
        profile['updated_at'] = datetime.now().isoformat(timespec='seconds')
        with open(self.profile_file, 'w', encoding='utf-8') as f:
            json.dump(profile, f, ensure_ascii=False, indent=2)
    
    def get_input(self, prompt, default='', required=False):
        while True:
            value = input(f"{prompt} {'[必填]' if required else f'[默认: {default}]'}\: ")
            if value.strip():
                return value.strip()
            if not required:
                return default
            print("此项为必填，请重新输入")
    
    def get_yes_no(self, prompt, default='y'):
        while True:
            value = input(f"{prompt} [y/n] [默认: {default}]: ").lower()
            if value in ['y', 'yes', '']:
                return True
            if value in ['n', 'no']:
                return False
            print("请输入 y 或 n")
    
    def get_age(self):
        while True:
            value = input("请输入您的年龄: ")
            if value.isdigit() and 1 <= int(value) <= 150:
                return int(value)
            print("请输入有效的年龄")
    
    def get_gender(self):
        while True:
            value = input("请输入您的性别 (男/女): ").strip()
            if value in ['男', '女']:
                return value
            print("请输入 男 或 女")
    
    def get_health_conditions(self):
        conditions = []
        common_conditions = ['高血压', '糖尿病', '冠心病', '哮喘', '失眠', '焦虑', '胃炎', '高血脂', '骨质疏松']
        print("\n请选择您的健康状况（可多选，输入编号，用空格分隔，回车结束）:")
        for i, condition in enumerate(common_conditions, 1):
            print(f"{i}. {condition}")
        print("0. 以上都没有")
        
        while True:
            input_str = input("请输入编号: ")
            if not input_str.strip():
                break
            
            try:
                choices = [int(x) for x in input_str.split()]
                for choice in choices:
                    if 1 <= choice <= len(common_conditions):
                        condition = common_conditions[choice-1]
                        if condition not in conditions:
                            conditions.append(condition)
                    elif choice == 0:
                        conditions = []
                        break
                break
            except ValueError:
                print("请输入有效的编号")
        
        other = input("请输入其他健康状况（没有请回车）: ")
        if other.strip():
            conditions.append(other.strip())
        
        return conditions
    
    def get_allergies(self):
        allergies = []
        common_allergies = ['花生', '海鲜', '牛奶', '鸡蛋', '青霉素', '磺胺类药物', '尘螨', '花粉']
        print("\n请选择您的过敏情况（可多选，输入编号，用空格分隔，回车结束）:")
        for i, allergy in enumerate(common_allergies, 1):
            print(f"{i}. {allergy}")
        print("0. 没有过敏")
        
        while True:
            input_str = input("请输入编号: ")
            if not input_str.strip():
                break
            
            try:
                choices = [int(x) for x in input_str.split()]
                for choice in choices:
                    if 1 <= choice <= len(common_allergies):
                        allergy = common_allergies[choice-1]
                        if allergy not in allergies:
                            allergies.append(allergy)
                    elif choice == 0:
                        allergies = []
                        break
                break
            except ValueError:
                print("请输入有效的编号")
        
        other = input("请输入其他过敏情况（没有请回车）: ")
        if other.strip():
            allergies.append(other.strip())
        
        return allergies
    
    def get_habits(self):
        habits = {
            'diet': '',
            'exercise': '',
            'sleep': '',
            'smoking': '未知',
            'alcohol': '未知',
        }
        
        diet_choices = ['正常饮食', '低盐饮食', '低糖饮食', '低脂饮食', '素食', '高蛋白饮食']
        print("\n请选择您的饮食习惯:")
        for i, choice in enumerate(diet_choices, 1):
            print(f"{i}. {choice}")
        diet_input = input("请输入编号: ")
        if diet_input.isdigit() and 1 <= int(diet_input) <= len(diet_choices):
            habits['diet'] = diet_choices[int(diet_input)-1]
        
        exercise_freq = input("请输入您的运动频率（如：每天、每周3次等）: ")
        if exercise_freq.strip():
            habits['exercise'] = exercise_freq.strip()
        
        sleep_hours = input("请输入您的平均睡眠时间（如：7小时）: ")
        if sleep_hours.strip():
            habits['sleep'] = sleep_hours.strip()
        
        if self.get_yes_no("您是否吸烟？"):
            habits['smoking'] = '是'
        else:
            habits['smoking'] = '否'
        
        if self.get_yes_no("您是否饮酒？"):
            habits['alcohol'] = '是'
        else:
            habits['alcohol'] = '否'
        
        return habits
    
    def initialize(self):
        print("====================================")
        print("      个人健康智能体 - 初始化")
        print("====================================")
        print("请填写以下信息，帮助我更好地为您提供健康管理服务\n")
        
        profile = self.load_profile()
        
        profile['name'] = self.get_input("请输入您的姓名", profile.get('name', ''))
        profile['age'] = self.get_age()
        profile['gender'] = self.get_gender()
        profile['health_conditions'] = self.get_health_conditions()
        profile['allergies'] = self.get_allergies()
        profile['habit_patterns'] = self.get_habits()
        
        goal = input("请输入您的健康目标（如：控制血压、减肥等）: ")
        if goal.strip():
            profile['goals'] = [goal.strip()]
        
        print("\n====================================")
        print("初始化完成！以下是您的个人健康档案:")
        print("====================================")
        print(f"姓名: {profile['name']}")
        print(f"年龄: {profile['age']}岁")
        print(f"性别: {profile['gender']}")
        print(f"健康状况: {', '.join(profile['health_conditions']) if profile['health_conditions'] else '无'}")
        print(f"过敏情况: {', '.join(profile['allergies']) if profile['allergies'] else '无'}")
        print(f"健康目标: {', '.join(profile['goals']) if profile['goals'] else '无'}")
        print(f"饮食习惯: {profile['habit_patterns']['diet']}")
        print(f"运动频率: {profile['habit_patterns']['exercise']}")
        print(f"睡眠时间: {profile['habit_patterns']['sleep']}")
        print(f"吸烟情况: {profile['habit_patterns']['smoking']}")
        print(f"饮酒情况: {profile['habit_patterns']['alcohol']}")
        
        if self.get_yes_no("确认保存以上信息？"):
            self.save_profile(profile)
            print(f"\n个人健康档案已保存到: {self.profile_file}")
            print("您可以随时通过语音更新这些信息，例如：'我叫张三'、'我今年60岁'等")
        else:
            print("\n初始化已取消")

if __name__ == '__main__':
    initializer = ProfileInitializer()
    initializer.initialize()
