/* 本地学术动态附件识别与发布界面 */

document.addEventListener("DOMContentLoaded", () => {
    const fileInput = document.querySelector("#news-file");
    const form = document.querySelector("#news-form");
    const metadataPanel = document.querySelector("[data-metadata-panel]");
    const status = document.querySelector("[data-manager-status]");
    const textPreview = document.querySelector("[data-text-preview]");
    const recognitionNote = document.querySelector("[data-recognition-note]");
    const selectedFile = document.querySelector("[data-selected-file]");
    const savedRecords = document.querySelector("[data-saved-records]");
    const saveButton = form?.querySelector('button[type="submit"]');
    const logoutButton = document.querySelector("[data-admin-logout]");

    let currentFile = null;

    const categoryLabels = {
        meeting: "组会",
        conference: "学术会议",
        lecture: "学术报告",
        project: "项目进展",
        team: "团队活动",
        other: "学术动态"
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
        ["category", "date", "title", "summary"].forEach((name) => {
            setFormValue(name, result[name]);
        });

        textPreview.textContent = result.textPreview || "该附件未提取到可预览文字。";
        recognitionNote.textContent = result.recognitionNote || "请人工核对识别结果。";
        const pageText = result.pages ? ` · ${result.pages} 页` : "";
        selectedFile.textContent = `${result.originalFilename}${pageText}`;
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

    async function analyzeFile(file) {
        const formData = new FormData();
        formData.append("file", file);

        setStatus("正在识别附件内容，请稍候……", "working");
        metadataPanel.hidden = true;

        const response = await fetch("/api/news/analyze", {
            method: "POST",
            body: formData
        });
        const payload = await readJson(response);
        fillForm(payload.result);
        setStatus("识别完成，请核对下方信息后发布。", "success");
    }

    function createSavedRecord(record) {
        const article = document.createElement("article");
        article.className = "saved-record";

        const meta = document.createElement("span");
        meta.className = "saved-record-meta";
        meta.textContent = `${record.date} · ${categoryLabels[record.category] || "学术动态"}`;

        const title = document.createElement("h3");
        title.textContent = record.title;

        const summary = document.createElement("p");
        summary.className = "saved-record-summary";
        summary.textContent = record.summary;

        const links = document.createElement("div");
        links.className = "saved-record-links";

        const attachment = document.createElement("a");
        attachment.href = record.attachment;
        attachment.target = "_blank";
        attachment.rel = "noopener";
        attachment.textContent = "查看附件";

        const publicPage = document.createElement("a");
        publicPage.href = "https://yoonacyw.github.io/road-engineering-research-group-website/news.html";
        publicPage.target = "_blank";
        publicPage.rel = "noopener";
        publicPage.textContent = "打开动态页";

        links.append(attachment, publicPage);
        article.append(meta, title, summary, links);
        return article;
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

    async function loadSavedRecords() {
        try {
            const response = await fetch("/api/news", { cache: "no-store" });
            const payload = await readJson(response);
            savedRecords.innerHTML = "";

            if (payload.records.length === 0) {
                const empty = document.createElement("p");
                empty.className = "empty-records";
                empty.textContent = "尚未通过管理器发布学术动态。";
                savedRecords.appendChild(empty);
                return;
            }

            [...payload.records].reverse().forEach((record) => {
                savedRecords.appendChild(createSavedRecord(record));
            });
        } catch (error) {
            savedRecords.innerHTML = "";
            const message = document.createElement("p");
            message.className = "empty-records";
            message.textContent = error.message;
            savedRecords.appendChild(message);
        }
    }

    fileInput?.addEventListener("change", async () => {
        const [file] = fileInput.files;
        if (!file) return;

        currentFile = file;
        try {
            await analyzeFile(file);
        } catch (error) {
            currentFile = null;
            metadataPanel.hidden = true;
            setStatus(error.message, "error");
        }
    });

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!currentFile) {
            setStatus("请先选择并识别学术动态附件。", "error");
            return;
        }

        const formData = new FormData(form);
        formData.append("file", currentFile);

        saveButton.disabled = true;
        saveButton.textContent = "正在发布……";
        setStatus("正在保存动态和附件……", "working");

        try {
            const response = await fetch("/api/news", {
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
            saveButton.textContent = "确认并发布动态";
        }
    });

    initializeCloudSession();
    loadSavedRecords();
});
