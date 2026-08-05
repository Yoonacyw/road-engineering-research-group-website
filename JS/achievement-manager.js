document.addEventListener("DOMContentLoaded", () => {
    const fileInput = document.querySelector("#achievement-file");
    const form = document.querySelector("#achievement-form");
    const metadataPanel = document.querySelector("[data-metadata-panel]");
    const status = document.querySelector("[data-manager-status]");
    const textPreview = document.querySelector("[data-text-preview]");
    const selectedFile = document.querySelector("[data-selected-file]");
    const savedRecords = document.querySelector("[data-saved-records]");
    const saveButton = form?.querySelector('button[type="submit"]');
    const cancelButton = document.querySelector("[data-cancel-edit]");
    const logoutButton = document.querySelector("[data-admin-logout]");
    let currentFile = null;
    let editRecordId = "";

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
        if (field) field.value = value ?? "";
    }

    function fillForm(result) {
        ["type", "year", "title", "authorLine", "authors", "journal", "citation", "doi"].forEach((name) => {
            setFormValue(name, result[name]);
        });
        textPreview.textContent = result.textPreview || "该 PDF 未提取到可预览文字。";
        selectedFile.textContent = `${result.originalFilename} · ${result.pages} 页`;
        metadataPanel.hidden = false;
        metadataPanel.scrollIntoView({ behavior: "smooth", block: "start" });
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
        saveButton.textContent = "确认并保存成果";
        selectedFile.textContent = "";
        setStatus(message, state);
    }

    function beginEdit(record) {
        editRecordId = record.id;
        currentFile = null;
        fileInput.value = "";
        ["type", "year", "title", "authorLine", "authors", "journal", "citation", "doi"].forEach((name) => {
            setFormValue(name, record[name]);
        });
        setFormValue("id", record.id);
        textPreview.textContent = "修改信息时保留原 PDF 附件。";
        selectedFile.textContent = record.originalFilename || "原 PDF 附件保持不变";
        metadataPanel.hidden = false;
        cancelButton.hidden = false;
        saveButton.textContent = "保存成果修改";
        setStatus("已载入成果信息，修改后点击保存", "working");
        metadataPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    async function analyzeFile(file) {
        const data = new FormData();
        data.append("file", file);
        setStatus("正在识别 PDF 信息，请稍候……", "working");
        metadataPanel.hidden = true;
        const payload = await readJson(await fetch("/api/analyze", { method: "POST", body: data }));
        fillForm(payload.result);
        setStatus("识别完成，请核对下方信息后保存。", "success");
    }

    function createSavedRecord(record) {
        const article = document.createElement("article");
        article.className = "saved-record";
        const meta = document.createElement("span");
        meta.className = "saved-record-meta";
        meta.textContent = `${record.year} · ${typeLabels[record.type] || "其他成果"}`;
        const title = document.createElement("h3");
        title.textContent = record.title;
        const filename = document.createElement("p");
        filename.textContent = record.originalFilename || "PDF 附件";
        const actions = document.createElement("div");
        actions.className = "saved-record-links";
        const edit = document.createElement("button");
        edit.type = "button";
        edit.textContent = "修改信息";
        edit.addEventListener("click", () => beginEdit(record));
        const view = document.createElement("a");
        view.href = record.pdf;
        view.target = "_blank";
        view.rel = "noopener";
        view.textContent = "浏览 PDF";
        actions.append(edit, view);
        article.append(meta, title, filename, actions);
        return article;
    }

    async function loadSavedRecords() {
        try {
            const payload = await readJson(await fetch("/api/achievements", { cache: "no-store" }));
            savedRecords.innerHTML = "";
            if (!payload.records.length) {
                savedRecords.innerHTML = '<p class="empty-records">尚未添加成果。</p>';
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
        if (file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf")) {
            setStatus("请选择 PDF 文件。", "error");
            return;
        }
        editRecordId = "";
        currentFile = file;
        cancelButton.hidden = true;
        saveButton.textContent = "确认并保存成果";
        try {
            await analyzeFile(file);
        } catch (error) {
            currentFile = null;
            setStatus(error.message, "error");
        }
    });

    cancelButton?.addEventListener("click", () => resetEditor());

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!editRecordId && !currentFile) {
            setStatus("请先选择并识别 PDF 文件。", "error");
            return;
        }
        const data = new FormData(form);
        if (editRecordId) data.set("id", editRecordId);
        if (currentFile) data.set("file", currentFile);
        saveButton.disabled = true;
        setStatus(editRecordId ? "正在保存成果修改……" : "正在保存成果和 PDF……", "working");
        try {
            const payload = await readJson(await fetch("/api/achievements", {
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
