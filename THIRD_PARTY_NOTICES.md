# 来源与第三方说明

本独立仓库从 [原 Noodle_Agent 工程](https://github.com/JaegerZhao/Noodle_Agent) 的产品探索和设计工作开始。许可证保持原工程的 AGPL-3.0，原 LICENSE 文本未改。

G1 PDF 接入参考旧项目 adapters/mineru.py 的申请上传地址、轮询和 content_list 规范化流程。新适配器按 MinerU v4 官方接口独立实现，保留明确的页码检查和出站授权。

- [MinerU v4 API](https://mineru.net/doc/docs/index_en/) 以 HTTPS 服务方式调用，解析模型和权重由服务提供方运行。
- [jieba](https://github.com/fxsjy/jieba) 0.42.1（MIT）用于本地中文分词，由依赖锁安装；未将其源码复制进业务模块。
- [pypdf](https://github.com/py-pdf/pypdf) 由依赖锁安装，本次版本7.2.0，用于验证 PDF 页树、页数和加密状态。
- [pgvector Python](https://github.com/pgvector/pgvector-python) 0.4.2（MIT，已核对安装包元数据）用于 SQLAlchemy 的向量类型与编码，PostgreSQL 中的 vector 扩展仍由数据库镜像提供。
- [Hugging Face tokenizers](https://github.com/huggingface/tokenizers/tree/v0.22.2) 0.22.2（[Apache-2.0](https://github.com/huggingface/tokenizers/blob/v0.22.2/LICENSE)）用于读取本地 tokenizer JSON，依赖由锁文件安装。
- [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) 仓库标注 Apache-2.0。第三轮仅使用其提交 `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3` 的 tokenizer.json 作为参考计数器，不运行或分发模型权重；资产由用户另行下载，不随本仓库打包。文件 SHA-256 为 `def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a`，不据此声称与云端 tokenizer 相同。
- [阿里云同步 Embedding API](https://help.aliyun.com/en/model-studio/text-embedding-synchronous-api) 通过用户配置的 HTTPS 端点调用；本轮验证 `text-embedding-v4` 的1024维输出。API 服务、公开参考 tokenizer 与本项目代码分别记录，不混用许可或计费口径。

## 项目图谱依赖

以下版本来自 [Web 依赖锁](web/package-lock.json)，许可及版权信息按对应 npm 包内的 `LICENSE` 核对。

| 组件与来源 | 版本 | 许可与版权 | 使用范围 |
| --- | --- | --- | --- |
| [three](https://github.com/mrdoob/three.js) | 0.188.0 | MIT · Copyright © 2010-2026 three.js authors | [三维视图](web/src/SpatialGraph.tsx) 用透视相机、向量和 `OrbitControls` 投影节点、旋转与缩放 |
| [d3-force-3d](https://github.com/vasturiano/d3-force-3d) | 3.0.9 | MIT · Copyright (c) 2017 Vasco Asturiano | [空间布局](web/src/spatialLayout.ts) 计算连线与节点避让 |
| [@types/three](https://github.com/DefinitelyTyped/DefinitelyTyped/tree/master/types/three) | 0.188.0 | MIT · Copyright (c) Microsoft Corporation. | 开发期的 TypeScript 类型声明 |

上述组件的 MIT 许可条款如下。

```text
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

## 旧工程与设计参考

[旧代码参考清单](docs/legacy-reference-manifest.json) 只记录本地定向阅读文件的相对路径、大小和哈希。原工程当时含未提交修改，远端 HEAD 不能当作相同代码版本；此记录不代表新实现已复用通过。

未来每次移植代码或打包依赖时，在此记录组件、原始来源、版本/提交、许可文件和实际引入范围，保留应保留的声明。解析器代码、模型权重和外部 API 分别核对，不能因为能调用服务就认为可以重新分发模型。

蓝图中的 HomeKB、Basic Memory、QMD 等属于架构研究来源，不代表这些项目已经作为本仓库的依赖或复制代码。
