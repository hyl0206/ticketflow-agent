# 可选的中文词向量

默认检索用 BM25，无需额外文件。复跑 [BM25 和向量检索对比](evidence/m3/retrieval.md) 或启用 `dense`、`fallback` 时，用以下命令生成本地索引所需的向量。

```bash
uv run --locked --group vectors python -m scripts.prepare_vectors
uv run --locked python -m eval.retrieval --out var/retrieval
uv run --locked python -m scripts.verify_local
```

第一条命令会访问 GitHub 下载固定版本的源文件。在没有外网的环境，可以先把下方的原始 wheel 文件复制进来，在第一行末尾追加 `--wheel /path/to/file.whl`。转换程序将文件视为 ZIP 读取，不安装其中的模型包。默认输出 `var/fasttext-zh.npz`，不会提交到 Git。备齐文件后，额外的预训练资源测试就会运行。

## 资源与校验

- 向量取自 [Explosion zh_core_web_md 3.8.0](https://github.com/explosion/spacy-models/releases/tag/zh_core_web_md-3.8.0) 内的 Explosion fastText Vectors，基于 OSCAR Common Crawl 和 Wikipedia，CBOW 训练，300 维。该 wheel 的 `LICENSES_SOURCES` 将此向量列为 [CC0](https://creativecommons.org/publicdomain/zero/1.0/)。
- [转换脚本](../scripts/prepare_vectors.py) 验证源文件 SHA-256、许可声明及矩阵形状。转换产物只包含词到行号的映射、词向量和来源摘要。加载时禁用 pickle。
- 源 wheel SHA-256 为 `bcf300540fbd15b1b0aac358f327f2a31de8992b346162d5600f843514da0e98`。
- 本次实验的 NPZ SHA-256 为 `b3029294c6405fdf145598e05e8df547c81369b2d3f6c58ed3f9813bb7603925`。

## 运行时选择

真实 Java 接入模式下，设置 `SEARCH_METHOD=fallback` 和 `VECTOR_PATH=var/fasttext-zh.npz` 可在没有适用的词面候选时尝试向量检索。`SEARCH_METHOD=dense` 直接走向量排序。两者都要求显式准备资源，并遵守相同的错误码、适用条件和停止条件。只需看实验结论可以直接查阅[逐条结果](evidence/m3/retrieval.json)。
