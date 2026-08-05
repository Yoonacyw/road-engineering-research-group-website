# 学术动态附件待审核目录

此目录用于通过 GitHub 网页上传学术动态附件。支持 PDF、DOCX、TXT、MD、JPG、JPEG、PNG、WEBP，单个文件不超过 80 MB。

1. 在 GitHub 仓库中打开本目录，选择 **Add file → Upload files**，上传附件并提交到 `main`。
2. 等待 Actions 中的“识别学术动态附件（等待人工确认）”完成。
3. 打开自动生成的同名 `.json`，选择编辑，核对 `category`、`date`、`title`、`summary` 后提交。
4. 进入 **Actions → 发布已人工确认的学术动态 → Run workflow**。只有一个待发布附件时文件名可留空；否则填写完整附件名。
5. 发布成功后，原附件会移入 `files/news/年份/`，记录写入 `data/news.json` 和 `news.html`，随后网站自动重新部署。

注意：识别结果不会直接公开，必须先人工确认 JSON。请勿上传隐私文件或不应公开的材料。
