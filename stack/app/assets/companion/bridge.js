// 舞台把話交給 `DshCompanion`，App 的網頁外殼聽的是 `XlApp`。在電腦上看舞台時兩個都沒有，話就丟掉。
window.DshCompanion ??= { postMessage: (message) => window.XlApp?.postMessage(message) };
