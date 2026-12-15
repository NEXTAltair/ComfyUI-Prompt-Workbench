import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { PromptEditor } from "./prompt_editor.js?v=20261215-object-payload";
import { PromptEditor as UpstreamPromptEditor } from "./upstream/prompt_editor.js?v=20261215-object-payload";
import { initializeUiLanguage } from "./i18n.js";

const EXTENSION_NAME = "prompt.prompt-workbench";

function ensureStyles() {
  const id = "prompt-workbench-styles";
  if (document.getElementById(id)) return;
  const link = document.createElement("link");
  link.id = id;
  link.rel = "stylesheet";
  link.href = new URL("./prompt_workbench.css?v=20261215-object-payload", import.meta.url).href;
  document.head.append(link);
}

app.registerExtension({
  name: EXTENSION_NAME,
  async setup() {
    ensureStyles();
    await initializeUiLanguage();
  },
  getCustomWidgets() {
    return {
      PW_SECTIONS(node, inputName) {
        const widget = node.addWidget("text", inputName, null, () => {}, { serialize: true });
        return { widget };
      },
    };
  },
  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== "PromptWorkbench" && nodeData.name !== "PromptWorkbenchFork") return;
    const isFork = nodeData.name === "PromptWorkbenchFork";
    const previousCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function onNodeCreated() {
      const result = previousCreated?.apply(this, arguments);
      const prompt = this.widgets?.find((widget) => widget.name === "prompt");
      if (prompt && typeof this.addDOMWidget === "function") {
        if (isFork) {
          const negative = this.widgets?.find((widget) => widget.name === "negative");
          const outputFormat = this.widgets?.find((widget) => widget.name === "output_format");
          const sections_payload = this.widgets?.find((widget) => widget.name === "sections_payload");
          this.promptWorkbenchEditor = new PromptEditor(this, { prompt, negative, outputFormat, sections_payload }, api);
        } else {
          this.promptWorkbenchEditor = new UpstreamPromptEditor(this, { prompt }, api);
        }
      }
      return result;
    };
    const previousConfigured = nodeType.prototype.onConfigure;
    nodeType.prototype.onConfigure = function onConfigure() {
      const result = previousConfigured?.apply(this, arguments);
      this.promptWorkbenchEditor?.configureFromNode();
      const stabilize = () => this.promptWorkbenchEditor?.stabilizeLayout();
      stabilize();
      queueMicrotask(stabilize);
      requestAnimationFrame(stabilize);
      return result;
    };
  },
});
