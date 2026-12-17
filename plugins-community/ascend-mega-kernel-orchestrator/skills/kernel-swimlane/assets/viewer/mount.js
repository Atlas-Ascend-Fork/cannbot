// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

(() => {
  "use strict";
  const frames = Array.from(document.querySelectorAll("template[data-template]"));
  const root = document.getElementById("active-template");
  const selector = document.getElementById("template-selector");
  let current, dispose;
  function openTemplate() {
    let key;
    try {
      key = decodeURIComponent(location.hash.slice(1));
    } catch {
      key = "";
    }
    const value = key.startsWith("template=") ? key.slice(9) : key.split("/")[0];
    const next = frames.find(node => node.dataset.template === value) || frames[0];
    if (current === next) {
      if (dispose && dispose.navigate) dispose.navigate(key);
      return;
    }
    if (dispose) dispose();
    current = next;
    if (selector) selector.value = current.dataset.template;
    root.replaceChildren(current.content.cloneNode(true));
    const payload = root.querySelector("script[data-plan]");
    const data = JSON.parse(payload.textContent);
    payload.remove();
    dispose = window.mountSwimlane(root, data, payload.dataset.prefix);
  }
  if (selector) selector.addEventListener("change", () => {
    location.hash = "template=" + encodeURIComponent(selector.value);
  });
  window.addEventListener("hashchange", openTemplate);
  openTemplate();
})();
