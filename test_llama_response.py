#!/usr/bin/env python3
"""
测试llama-server的响应格式
"""

from openai import OpenAI
import json

# 配置OpenAI客户端
client = OpenAI(
    base_url="http://localhost:9099/v1",
    api_key="not-needed"
)

# 测试消息
messages = [
    {"role": "user", "content": "你好"}
]

print("发送请求到llama-server...")

# 发送请求
response = client.chat.completions.create(
    model="Qwen3.5-4B-UD-Q4_K_XL",
    messages=messages,
    stream=False
)

print("\n=== 响应对象类型 ===")
print(f"响应类型: {type(response)}")
print(f"choices类型: {type(response.choices)}")
print(f"第一个choice类型: {type(response.choices[0])}")
print(f"message类型: {type(response.choices[0].message)}")

print("\n=== 响应属性 ===")
print(f"响应属性: {dir(response)}")
print(f"choice属性: {dir(response.choices[0])}")
print(f"message属性: {dir(response.choices[0].message)}")

print("\n=== 响应内容 ===")
print(f"content: '{response.choices[0].message.content}'")

print("\n=== 响应原始数据 ===")
response_dict = response.model_dump()
print(json.dumps(response_dict, indent=2, ensure_ascii=False))

# 检查reasoning_content
print("\n=== 查找reasoning_content ===")
if 'choices' in response_dict and response_dict['choices']:
    choice = response_dict['choices'][0]
    if 'reasoning_content' in choice:
        print(f"找到reasoning_content: {choice['reasoning_content'][:100]}...")
    elif 'message' in choice and 'reasoning_content' in choice['message']:
        print(f"找到reasoning_content in message: {choice['message']['reasoning_content'][:100]}...")
    else:
        print("未找到reasoning_content")

print("\n测试完成！")