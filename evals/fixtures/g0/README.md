# G0 小资料：公开样例与本机资料

首批共12份：本目录7份自建小样例，另有5份用户指定的本机资料。只使用 Markdown 和 PDF。

## 哪些可以公开

本目录样例由本项目自建，按仓库 LICENSE 提供：一份两章 Markdown、一份同内容副本、两篇人工章节笔记、一份空 Markdown、一份四页 PDF 和一份故意损坏的 PDF。

损坏 PDF 用来验证“文件读不了时如何报告”，不是可阅读文档。两篇笔记的 fixture_source/fixture_pages 只是测试说明；后续保存时需先登记真实源修订，再调用保存接口，不能把示意字段冒充服务已验证的绑定。

四页 PDF 由现有 ReportLab 工具生成，内容全部自建。G0 已核对其文字、页数和页面显示，不把它当模型生成结果。固定字节及内容指纹见 catalog.json。生成源码保留在 scripts/generate_g0_demo_pdf.py；默认直接使用已有 PDF，无需安装生成工具。

## 哪些只在本机使用

3份真实 PDF 分别用于课件、论文和长书场景，2份 Markdown 来自用户的个人面试复盘。原件未改动；选中内容的副本和机器路径只保存在被 Git 忽略的 .local/g0/ 中。未取得公开分发依据，不把原件、个人标题、正文或本机路径提交。

5份资料的公开目录只保留编号、格式和用途。本机清单为 .local/g0/sources.local.json。更多课程资料只记为后续候选，未批量复制或建索引。

## 怎样核对

从仓库根目录执行：

~~~shell
python scripts/check_g0_samples.py
python scripts/check_g0_samples.py --local-manifest .local/g0/sources.local.json
~~~

第一条只检查7份公开样例。第二条还检查本机5份副本是否与 G0 记录一致，需有本机清单和副本。

内容指纹是用来判断文件字节是否变化的 SHA-256 值。这些命令不能证明检索准确、权限有效或笔记忠实；后续行为预期见 [EXPECTATIONS](./EXPECTATIONS.md)。
