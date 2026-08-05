document.addEventListener("DOMContentLoaded", () => {
    const form = document.querySelector("#admin-login-form");
    const status = document.querySelector("[data-login-status]");
    const button = form?.querySelector('button[type="submit"]');

    function setStatus(message, state = "") {
        status.textContent = message;
        status.dataset.state = state;
    }

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();
        const data = new FormData(form);
        button.disabled = true;
        button.textContent = "正在验证……";
        setStatus("正在安全登录……", "working");
        try {
            const response = await fetch("/api/login", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    username: data.get("username"),
                    password: data.get("password")
                })
            });
            const payload = await response.json().catch(() => ({}));
            if (!response.ok || !payload.ok) {
                throw new Error(payload.message || "登录失败");
            }
            window.location.replace("/achievement-manager.html");
        } catch (error) {
            setStatus(error.message, "error");
        } finally {
            button.disabled = false;
            button.textContent = "安全登录";
        }
    });
});
