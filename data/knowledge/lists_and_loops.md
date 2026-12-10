# 列表与循环

> 内容整理自 Python 官方教程（https://docs.python.org/zh-cn/3/tutorial/），仅用于教学演示。

## 列表的创建与基本操作

<!-- 难度：简单 -->

列表用方括号创建，元素之间用逗号分隔。列表是有序可变序列，元素可以是不同类型。列表支持 `len()` 求长度、`in` 判断成员、`+` 拼接、`*` 重复等操作。

```python
numbers = [1, 2, 3, 4, 5]
fruits = ["apple", "banana", "cherry"]
mixed = [1, "hello", 3.14, True]
print(len(numbers))          # 5
print("apple" in fruits)     # True
```

## 列表索引与切片

<!-- 难度：困难 -->

列表索引从 0 开始，负数索引从末尾计数。切片 `[start:stop:step]` 是左闭右开区间，`stop` 不包含在结果中。省略 `start` 表示从头开始，省略 `stop` 表示到末尾。

```python
nums = [10, 20, 30, 40, 50]
print(nums[0])     # 10
print(nums[-1])    # 50
print(nums[1:4])   # [20, 30, 40]
print(nums[::2])   # [10, 30, 50]
```

## 列表常用方法

<!-- 难度：中等 -->

列表提供丰富方法：`append`、`extend`、`insert`、`remove`、`pop`、`clear`、`index`、`count`、`sort`、`reverse`。`append` 在末尾追加单个元素，`extend` 追加多个元素。`pop` 弹出末尾元素并返回，`remove` 删除首个匹配值。`sort` 与 `reverse` 是原地操作，返回 `None`。

```python
fruits = ["apple", "banana"]
fruits.append("cherry")              # 末尾追加
fruits.extend(["date", "elderberry"])
fruits.remove("banana")
popped = fruits.pop()               # 弹出末尾
print(fruits)                       # ['apple', 'cherry', 'date']
```

## for 循环遍历列表

<!-- 难度：简单 -->

`for` 循环遍历可迭代对象，依次取出每个元素。循环体对每个元素执行一次。这是遍历列表最常用的方式。

```python
fruits = ["apple", "banana", "cherry"]
for fruit in fruits:
    print(fruit)
# apple
# banana
# cherry
```

## range 函数

<!-- 难度：中等 -->

`range(start, stop, step)` 生成整数序列。`stop` 不包含在结果中。省略 `start` 默认 0，省略 `step` 默认 1。常与 `for` 循环配合控制循环次数。

```python
for i in range(5):
    print(i)  # 0 1 2 3 4

for i in range(2, 6):
    print(i)  # 2 3 4 5

for i in range(0, 10, 2):
    print(i)  # 0 2 4 6 8
```

## while 循环

<!-- 难度：中等 -->

`while` 在条件为真时重复执行循环体。必须在循环体内更新条件变量，否则可能陷入死循环。适合循环次数不确定但终止条件明确的场景。

```python
n = 5
while n > 0:
    print(n)
    n -= 1
# 5 4 3 2 1
```

## break 与 continue

<!-- 难度：中等 -->

`break` 立即跳出整个循环。`continue` 跳过本次循环剩余代码，直接进入下一次迭代。两者通常配合 `if` 条件使用。

```python
for i in range(5):
    if i == 2:
        continue      # 跳过 2
    if i == 4:
        break         # 遇到 4 终止循环
    print(i)
# 0 1 3
```

## 列表推导式

<!-- 难度：困难 -->

列表推导式用简洁语法生成列表。基本形式为 `[表达式 for 变量 in 可迭代对象]`。可在末尾加 `if` 条件过滤元素。比手写 `for` 循环更简洁。

```python
squares = [x * x for x in range(5)]
print(squares)  # [0, 1, 4, 9, 16]

evens = [x for x in range(10) if x % 2 == 0]
print(evens)    # [0, 2, 4, 6, 8]
```

## 常见错误与避坑

<!-- 难度：中等 -->

索引越界是最常见错误，访问前应检查长度。切片是右开区间，`stop` 不包含在结果中。负数索引从末尾计数，`-1` 是最后一个元素。遍历时修改列表长度会出错，应遍历副本 `list[:]`。`sort` 与 `reverse` 原地操作返回 `None`，不要把返回值赋给变量。

```python
nums = [1, 2, 3]
# print(nums[3])   # IndexError: 列表索引越界
print(nums[-1])    # 3，负数索引从末尾计数
print(nums[0:3])   # [1, 2, 3]，切片右开区间
# 遍历时不要直接修改原列表，可遍历副本
for x in nums[:]:
    print(x)
```
