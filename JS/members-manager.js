document.addEventListener("DOMContentLoaded", () => {
    const form = document.querySelector("#member-form");
    const fileInput = document.querySelector("#member-photo");
    const photoPreview = document.querySelector("[data-member-photo-preview]");
    const photoLabel = document.querySelector("[data-member-photo-label]");
    const status = document.querySelector("[data-manager-status]");
    const savedRecords = document.querySelector("[data-saved-records]");
    const saveButton = form?.querySelector('button[type="submit"]');
    const cancelButton = document.querySelector("[data-cancel-edit]");
    const formTitle = document.querySelector("[data-member-form-title]");
    const logoutButton = document.querySelector("[data-admin-logout]");
    let currentFile = null;
    let editRecordId = "";

    const categoryLabels = {
        faculty: "教师团队",
        postdoc: "博士后",
        student: "在校学生",
        alumni: "毕业成员"
    };

    function setStatus(message, state = "") {
        status.textContent = message;
        status.dataset.state = state;
    }

    async function readJson(response) {
        const payload = await response.json().catch(() => ({}));
        if (!response.ok || !payload.ok) {
            if (response.status === 401) window.location.replace("/admin-login.html");
            throw new Error(payload.message || "操作失败");
        }
        return payload;
    }

    function setPreview(url, label) {
        if (url) {
            photoPreview.src = url;
            photoPreview.hidden = false;
            photoLabel.textContent = label || "已选择照片";
        } else {
            photoPreview.removeAttribute("src");
            photoPreview.hidden = true;
            photoLabel.textContent = "点击选择成员照片";
        }
    }

    function setFormValue(name, value) {
        const field = form.elements.namedItem(name);
        if (field) field.value = value ?? "";
    }

    function resetEditor() {
        form.reset();
        setFormValue("order", "100");
        editRecordId = "";
        currentFile = null;
        fileInput.value = "";
        cancelButton.hidden = true;
        formTitle.textContent = "新增团队成员";
        saveButton.textContent = "保存团队成员";
        setPreview("", "");
        setStatus("等待填写成员信息");
    }

    function beginEdit(record) {
        editRecordId = record.id;
        currentFile = null;
        fileInput.value = "";
        ["category", "year", "name", "role", "affiliation", "title", "summary", "order"].forEach((name) => {
            setFormValue(name, record[name]);
        });
        setFormValue("id", record.id);
        setFormValue("tags", Array.isArray(record.tags) ? record.tags.join("，") : "");
        setPreview(record.photo || "", "当前照片（可重新选择）");
        formTitle.textContent = `修改成员：${record.name}`;
        saveButton.textContent = "保存修改";
        cancelButton.hidden = false;
        setStatus("已载入成员信息，修改后点击保存", "working");
        form.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    function createSavedRecord(record) {
        const article = document.createElement("article");
        article.className = "saved-record member-saved-record";
        const photo = document.createElement("div");
        photo.className = "saved-member-photo";
        if (record.photo) {
            const image = document.createElement("img");
            image.src = record.photo;
            image.alt = record.name;
            photo.appendChild(image);
        } else {
            photo.textContent = "无照片";
        }
        const content = document.createElement("div");
        const meta = document.createElement("span");
        meta.className = "saved-record-meta";
        meta.textContent = `${categoryLabels[record.category] || "团队成员"}${record.year ? ` · ${record.year}` : ""}`;
        const title = document.createElement("h3");
        title.textContent = record.name;
        const summary = document.createElement("p");
        summary.className = "saved-record-summary";
        summary.textContent = record.summary;
        content.append(meta, title, summary);
        const actions = document.createElement("div");
        actions.className = "saved-record-links";
        const edit = document.createElement("button");
        edit.type = "button";
        edit.textContent = "修改信息";
        edit.addEventListener("click", () => beginEdit(record));
        actions.appendChild(edit);
        article.append(photo, content, actions);
        return article;
    }

    async function loadSavedRecords() {
        try {
            const payload = await readJson(await fetch("/api/members", { cache: "no-store" }));
            savedRecords.innerHTML = "";
            if (!payload.records.length) {
                savedRecords.innerHTML = '<p class="empty-records">尚未添加团队成员。</p>';
                return;
            }
            payload.records.forEach((record) => savedRecords.appendChild(createSavedRecord(record)));
        } catch (error) {
            savedRecords.innerHTML = "";
            const message = document.createElement("p");
            message.className = "empty-records";
            message.textContent = error.message;
            savedRecords.appendChild(message);
        }
    }

    fileInput?.addEventListener("change", () => {
        const [file] = fileInput.files;
        currentFile = file || null;
        if (file) setPreview(URL.createObjectURL(file), file.name);
    });

    cancelButton?.addEventListener("click", resetEditor);

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!editRecordId && !currentFile) {
            setStatus("新增成员时请先选择照片", "error");
            return;
        }
        const data = new FormData(form);
        if (currentFile) data.set("file", currentFile);
        if (editRecordId) data.set("id", editRecordId);
        saveButton.disabled = true;
        setStatus(editRecordId ? "正在保存修改……" : "正在保存成员和照片……", "working");
        try {
            const payload = await readJson(await fetch("/api/members", {
                method: editRecordId ? "PUT" : "POST",
                body: data
            }));
            resetEditor();
            setStatus(payload.message, "success");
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
