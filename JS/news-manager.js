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
    const cancelButton = document.querySelector("[data-cancel-edit]");
    const logoutButton = document.querySelector("[data-admin-logout]");
    let currentFile = null;
    let editRecordId = "";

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
        if (field) field.value = value ?? "";
    }

    async function readJson(response) {
        const payload = await response.json().catch(() => ({}));
        if (!response.ok || !payload.ok) {
            if (response.status === 401) window.location.replace("/admin-login.html");
            throw new Error(payload.message || "操作失败");
        }
        return payload;
    }

    function resetEditor(message = "等待选择文件", state = "") {
        form.reset();
        fileInput.value = "";
        currentFile = null;
        editRecordId = "";
        metadataPanel.hidden = true;
        cancelButton.hidden = true;
        saveButton.textContent = "确认并发布动态";
        selectedFile.textContent = "";
        setStatus(message, state);
    }

    function fillForm(result) {
        ["category", "date", "title", "summary"].forEach((name) => setFormValue(name, result[name]));
        textPreview.textContent = result.textPreview || "该附件未提取到可预览文字。";
        recognitionNote.textContent = result.recognitionNote || "请人工核对识别结果。";
        selectedFile.textContent = `${result.originalFilename}${result.pages ? ` · ${result.pages} 页` : ""}`;
        metadataPanel.hidden = false;
        metadataPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    function beginEdit(record) {
        editRecordId = record.id;
        currentFile = null;
        fileInput.value = "";
        ["category", "date", "title", "summary"].forEach((name) => setFormValue(name, record[name]));
        setFormValue("id", record.id);
        textPreview.textContent = "修改信息时保留原动态附件。";
        recognitionNote.textContent = "您可以直接修改日期、分类、标题和摘要。";
        selectedFile.textContent = record.originalFilename || "原附件保持不变";
        metadataPanel.hidden = false;
        cancelButton.hidden = false;
        saveButton.textContent = "保存动态修改";
        setStatus("已载入动态信息，修改后点击保存", "working");
        metadataPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    async function analyzeFile(file) {
        const data = new FormData();
        data.append("file", file);
        setStatus("正在识别附件内容，请稍候……", "working");
        metadataPanel.hidden = true;
        const payload = await readJson(await fetch("/api/news/analyze", { method: "POST", body: data }));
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
        const actions = document.createElement("div");
        actions.className = "saved-record-links";
        const edit = document.createElement("button");
        edit.type = "button";
        edit.textContent = "修改信息";
        edit.addEventListener("click", () => beginEdit(record));
        actions.append(edit);
        if (record.attachment) {
            const attachment = document.createElement("a");
            attachment.href = record.attachment;
            attachment.target = "_blank";
            attachment.rel = "noopener";
            attachment.textContent = "查看附件";
            actions.append(attachment);
        }
        article.append(meta, title, summary, actions);
        return article;
    }

    async function loadSavedRecords() {
        try {
            const payload = await readJson(await fetch("/api/news", { cache: "no-store" }));
            savedRecords.innerHTML = "";
            if (!payload.records.length) {
                savedRecords.innerHTML = '<p class="empty-records">尚未发布学术动态。</p>';
                return;
            }
            [...payload.records].reverse().forEach((record) => savedRecords.appendChild(createSavedRecord(record)));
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
        editRecordId = "";
        currentFile = file;
        cancelButton.hidden = true;
        saveButton.textContent = "确认并发布动态";
        try {
            await analyzeFile(file);
        } catch (error) {
            currentFile = null;
            metadataPanel.hidden = true;
            setStatus(error.message, "error");
        }
    });

    cancelButton?.addEventListener("click", () => resetEditor());

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!editRecordId && !currentFile) {
            setStatus("请先选择并识别学术动态附件。", "error");
            return;
        }
        const data = new FormData(form);
        if (editRecordId) data.set("id", editRecordId);
        if (currentFile) data.set("file", currentFile);
        saveButton.disabled = true;
        setStatus(editRecordId ? "正在保存动态修改……" : "正在保存动态和附件……", "working");
        try {
            const payload = await readJson(await fetch("/api/news", {
                method: editRecordId ? "PUT" : "POST",
                body: data
            }));
            resetEditor(payload.message, "success");
            await loadSavedRecords();
        } catch (error) {
            setStatus(error.message, "error");
        } finally {
            saveButton.disabled = false;
        }
    });

    logoutButton?.addEventListener("click", async () => {
        await fetch("/api/logout", { method: "POST" });
        window.location.replace("/admin-login.html");
    });

    loadSavedRecords();
});
