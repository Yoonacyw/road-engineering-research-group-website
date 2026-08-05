# 课题组网站（GitHub Pages 版本）

本项目已配置为 GitHub Pages 静态网站。公开网页的原有内容、布局和相对链接保持不变；部署时会自动生成只包含八个公开页面及其 CSS、JavaScript、图片、成果/动态附件的 `_site` 目录。

## 首次创建 GitHub 网站

1. 在 GitHub 新建一个仓库，建议选择 **Public**，默认分支使用 `main`。
2. 将本目录中的全部源文件上传到仓库。不要上传 `.idea`、`.venv`、`tmp` 或 `_site`；它们已写入 `.gitignore`。
3. 打开仓库 **Settings → Pages**，将 **Source** 选择为 **GitHub Actions**。
4. 打开 **Actions**，等待“部署课题组网站到 GitHub Pages”完成。
5. 项目仓库的网址通常为 `https://你的用户名.github.io/仓库名/`；若仓库名是 `你的用户名.github.io`，网址为 `https://你的用户名.github.io/`。

## 在线更新成果

1. 在 GitHub 的 `incoming-achievements` 目录上传 PDF。
2. 等待“识别成果 PDF（等待人工确认）”生成同名 JSON。
3. 在线编辑 JSON，核对题名、作者、年份等字段。
4. 在 Actions 手动运行“发布已人工确认的成果”。发布成功后网站会自动重新部署。

## 在线更新学术动态

按照 `incoming-news/README.md` 上传附件、检查识别 JSON，再手动运行“发布已人工确认的学术动态”。

## 本地管理员界面

双击 `启动网站内容管理器.bat` 可在本机继续使用成果上传界面和学术动态界面。管理员 HTML、管理器 JavaScript/CSS、Python 后端、待审核目录以及 GitHub 配置不会被复制到公开网站目录。

GitHub Pages 只托管静态文件，因此公开网址中不提供可写入仓库的管理员表单；在线管理通过 GitHub 的文件上传、人工审核和 Actions 完成。

## 本地检查公开站点

```powershell
python tools/build_pages_site.py --output _site
python -m http.server 8000 --directory _site
```

随后访问 `http://127.0.0.1:8000/`。`_site` 是临时构建产物，不需要手工上传。
