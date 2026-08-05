/* 本地成果 PDF 识别与保存界面 */

document.addEventListener("DOMContentLoaded", () => {
    const fileInput = document.querySelector("#achievement-file");
    const form = document.querySelector("#achievement-form");
    const metadataPanel = document.querySelector("[data-metadata-panel]");
    const status = document.querySelector("[data-manager-status]");
    const textPreview = document.querySelector("[data-text-preview]");
    const selectedFile = document.querySelector("[data-selected-file]");
    const savedRecords = document.querySelector("[data-saved-records]");
    const saveButton = form?.querySelector('button[type="submit"]');
    const logoutButton = document.querySelector("[data-admin-logout]");

    let currentFile = null;

    const typeLabels = {
        project: "科研与教改项目",
        paper: "学术论文",
        "intellectual-property": "专利与软件著作权",
        award: "竞赛与科研奖励"
    };

    function setStatus(message, state = "") {
        status.textContent = message;
        status.dataset.state = state;
    }

    function setFormValue(name, value) {
        const field = form.elements.namedItem(name);
        if (field) field.value = value || "";
    }

    function fillForm(result) {
        [
            "type",
            "year",
            "title",
            "authorLine",
            "authors",
            "journal",
            "citation",
            "doi"
        ].forEach((name) => setFormValue(name, result[name]));

        textPreview.textContent =
            result.textPreview || "该 PDF 未提取到可预览文字。";
        selectedFile.textContent =
            `${result.originalFilename} · ${result.pages} 页`;
        metadataPanel.hidden = false;
        metadataPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    async function readJson(response) {
        const payload = await response.json().catch(() => ({
            ok: false,
            message: "服务器返回了无法识别的内容"
        }));
        if (!response.ok || !payload.ok) {
            if (response.status === 401) {
                window.location.replace("/admin-login.html");
            }
            throw new Error(payload.message || "操作失败");
        }
        return payload;
    }

    async function initializeCloudSession() {
        try {
            const response = await fetch("/api/session", { cache: "no-store" });
            if (!response.ok) return;
            const payload = await response.json();
            if (payload.authenticated) logoutButton.hidden = false;
        } catch (_) {
            // 本地管理器没有会话接口，保持退出按钮隐藏。
        }
    }

    logoutButton?.addEventListener("click", async () => {
        await fetch("/api/logout", { method: "POST" });
        window.location.replace("/admin-login.html");
    });

    async function analyzeFile(file) {
        const formData = new FormData();
        formData.append("file", file);

        setStatus("正在识别 PDF 信息，请稍候……", "working");
        metadataPanel.hidden = true;

        const response = await fetch("/api/analyze", {
            method: "POST",
            body: formData
        });
        const payload = await readJson(response);
        fillForm(payload.result);
        setStatus("识别完成，请核对下方信息后保存。", "success");
    }

    function createSavedRecord(record) {
        const article = document.createElement("article");
        article.className = "saved-record";

        const meta = document.createElement("span");
        meta.className = "saved-record-meta";
        meta.textContent =
            `${record.year} · ${typeLabels[record.type] || "其他成果"}`;

        const title = document.createElement("h3");
        title.textContent = record.title;

        const filename = document.createElement("p");
        filename.textContent = record.originalFilename || "PDF附件";

        const links = document.createElement("div");
        links.className = "saved-record-links";

        const view = document.createElement("a");
        view.href = record.pdf;
        view.target = "_blank";
        view.rel = "noopener";
        view.textContent = "浏览 PDF";

        const download = document.createElement("a");
        download.href = record.pdf;
        download.download = record.originalFilename || "achievement.pdf";
        download.textContent = "下载";

        links.append(view, download);
        article.append(meta, title, filename, links);
        return article;
    }

    async function loadSavedRecords() {
        try {
            const response = await fetch("/api/achievements", {
                cache: "no-store"
            });
            const payload = await readJson(response);
            savedRecords.innerHTML = "";

            if (payload.records.length === 0) {
                const empty = document.createElement("p");
                empty.className = "empty-records";
                empty.textContent = "尚未通过管理器添加成果。";
                savedRecords.appendChild(empty);
                return;
            }

            [...payload.records].reverse().forEach((record) => {
                savedRecords.appendChild(createSavedRecord(record));
            });
        } catch (error) {
            savedRecords.innerHTML =
                `<p class="empty-records">${error.message}</p>`;
        }
    }

    fileInput?.addEventListener("change", async () => {
        const [file] = fileInput.files;
        if (!file) return;

        if (
            file.type !== "application/pdf" &&
            !file.name.toLowerCase().endsWith(".pdf")
        ) {
            currentFile = null;
            setStatus("请选择 PDF 文件。", "error");
            return;
        }

        currentFile = file;
        try {
            await analyzeFile(file);
        } catch (error) {
            currentFile = null;
            setStatus(error.message, "error");
        }
    });

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!currentFile) {
            setStatus("请先选择并识别 PDF 文件。", "error");
            return;
        }

        const formData = new FormData(form);
        formData.append("file", currentFile);

        saveButton.disabled = true;
        saveButton.textContent = "正在保存……";
        setStatus("正在保存成果和 PDF……", "working");

        try {
            const response = await fetch("/api/achievements", {
                method: "POST",
                body: formData
            });
            const payload = await readJson(response);
            setStatus(payload.message, "success");
            currentFile = null;
            fileInput.value = "";
            metadataPanel.hidden = true;
            form.reset();
            await loadSavedRecords();
        } catch (error) {
            setStatus(error.message, "error");
        } finally {
            saveButton.disabled = false;
            saveButton.textContent = "确认并保存成果";
        }
    });

    initializeCloudSession();
    loadSavedRecords();
});
