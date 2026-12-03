# 来源与第三方说明

本独立仓库从 [原 Noodle_Agent 工程](https://github.com/JaegerZhao/Noodle_Agent) 的产品探索和设计工作开始。许可证保持原工程的 AGPL-3.0，原 LICENSE 文本未改。

G1 PDF 接入参考旧项目 adapters/mineru.py 的申请上传地址、轮询和 content_list 规范化流程。新适配器按 MinerU v4 官方接口独立实现，保留明确的页码检查和出站授权。

- [MinerU v4 API](https://mineru.net/doc/docs/index_en/) 以 HTTPS 服务方式调用，解析模型和权重由服务提供方运行。
- [jieba](https://github.com/fxsjy/jieba) 0.42.1（MIT）用于本地中文分词，由依赖锁安装；未将其源码复制进业务模块。
- [pypdf](https://github.com/py-pdf/pypdf) 由依赖锁安装，本次版本7.2.0，用于验证 PDF 页树、页数和加密状态。

[旧代码参考清单](docs/legacy-reference-manifest.json) 只记录本地定向阅读文件的相对路径、大小和哈希。原工程当时含未提交修改，远端 HEAD 不能当作相同代码版本；此记录不代表新实现已复用通过。

未来每次移植代码或打包依赖时，在此记录组件、原始来源、版本/提交、许可文件和实际引入范围，保留应保留的声明。解析器代码、模型权重和外部 API 分别核对，不能因为能调用服务就认为可以重新分发模型。

蓝图中的 HomeKB、Basic Memory、QMD 等属于架构研究来源，不代表这些项目已经作为本仓库的依赖或复制代码。
