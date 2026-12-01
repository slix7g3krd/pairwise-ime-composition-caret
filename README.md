# pairwise-ime-composition-caret

## 领域

应用开发

## 主题

输入法组合串与候选框定位

## 说明

候选框按文本测量定位、组合串按增量编辑同步、补全在组合期间挂起。

## 目录

- `web/__init__.py`
- `web/imecaret.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_imecaret.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
