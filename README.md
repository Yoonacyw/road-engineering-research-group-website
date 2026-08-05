# 课题组网站（GitHub Pages 版本）

本项目已配置为 GitHub Pages 静态网站。公开网页的原有内容、布局和相对链接保持不变；部署时会自动生成只包含八个公开页面及其 CSS、JavaScript、图片、成果/动态附件的 `_site` 目录。

## 首次创建 GitHub 网站

1. 在 GitHub 新建一个仓库，建议选择 **Public**，默认分支使用 `main`。
2. 将本目录中的全部源文件上传到仓库。不要上传 `.idea`、`.venv`、`tmp` 或 `_site`；它们已写入 `.gitignore`。
3. 打开仓库 **Settings → Pages**，将 **Source** 选择为 **GitHub Actions**。
4. 打开 **Actions**，等待“部署课题组网站到 GitHub Pages”完成。
5. 项目仓库的网址通常为 `https://你的用户名.github.io/仓库名/`；若仓库名是 `你的用户名.github.io`，网址为 `https://你的用户名.github.io/`。

## Render 管理员后台（推荐）

管理员可以在受密码保护的 Render 网页中统一管理团队成员、科研成果和学术动态。团队成员支持上传照片、姓名与简介；成果和动态支持附件识别。管理员核对并点击确认后，服务器会把图片或附件、JSON 和对应公开页面作为同一个 Git 提交写入 GitHub，随后 GitHub Pages 自动更新公开网站。

### 首次部署

1. 在 GitHub 创建 Fine-grained personal access token，仅授权本仓库，并给予 **Contents: Read and write**；不要把令牌写入任何文件。
2. 在本机运行 `python tools/generate_admin_secrets.py`，设置一个至少 12 个字符的管理员密码，并复制生成的 `ADMIN_PASSWORD_HASH`。密码本身不会显示，也不会写入项目。
3. 在 Render 选择 **New → Blueprint**，连接本仓库；Render 会读取根目录的 `render.yaml`。
4. 创建时填写 `ADMIN_GITHUB_TOKEN`、`ADMIN_USERNAME`、`ADMIN_PASSWORD_HASH`。`ADMIN_SESSION_SECRET` 由 Render 自动生成。
5. 部署完成后打开 Render 提供的 `https://...onrender.com/` 地址并登录。

Render 中的密钥只存放在环境变量中，仓库和公开网站均不包含管理员密码或 GitHub 令牌。

### 日常发布

1. 登录 Render 管理员后台。
2. 选择“团队成员”“科研成果”或“学术动态”。
3. 新增团队成员时上传照片并填写姓名、身份与简介；新增成果或动态时上传附件并核对识别结果。
4. 修改现有信息时，点击记录右侧的“修改信息”，编辑后保存。
5. 页面提示已提交 GitHub 后，等待 GitHub Pages 自动部署即可。

旧的 `incoming-achievements`、`incoming-news` 和 Actions 审核流程仍保留，作为管理员后台不可用时的备用方案。

## 本地管理员界面

双击 `启动网站内容管理器.bat` 可在本机继续使用团队成员、成果和学术动态管理界面。管理员 HTML、管理器 JavaScript/CSS、Python 后端、待审核目录以及 GitHub 配置不会被复制到公开网站目录。

本地模式不需要登录，也不会读取 Render 环境变量；云端模式使用 `python tools/achievement_manager.py --cloud` 启动，并在缺少密钥时拒绝启动。

## 本地检查公开站点

```powershell
python tools/build_pages_site.py --output _site
python -m http.server 8000 --directory _site
```

随后访问 `http://127.0.0.1:8000/`。`_site` 是临时构建产物，不需要手工上传。
