document.addEventListener("DOMContentLoaded", () => {
    const logoutButton = document.querySelector("[data-admin-logout]");
    logoutButton?.addEventListener("click", async () => {
        await fetch("/api/logout", { method: "POST" });
        window.location.replace("/admin-login.html");
    });
});
