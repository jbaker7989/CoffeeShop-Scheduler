// Shared, non-test support: the smallest DOM that react-dom/client needs to mount,
// commit and run real effects (layout before passive, child before parent) in Node.
// It must be imported before react-dom/client, which detects the DOM at load time.
import "./ui-harness.mts";

class FakeNode {
  nodeType: number;
  nodeName: string;
  childNodes: FakeNode[] = [];
  parentNode: FakeNode | null = null;
  ownerDocument: unknown = null;
  constructor(nodeType: number, nodeName: string) { this.nodeType = nodeType; this.nodeName = nodeName; }
  get firstChild() { return this.childNodes[0] ?? null; }
  get lastChild() { return this.childNodes.at(-1) ?? null; }
  get nextSibling() {
    const siblings = this.parentNode?.childNodes;
    return siblings ? siblings[siblings.indexOf(this) + 1] ?? null : null;
  }
  get textContent(): string { return this.childNodes.map((child) => child.textContent).join(""); }
  set textContent(value: string) {
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    if (value) this.appendChild(fakeDocument.createTextNode(value));
  }
  appendChild(child: FakeNode) { return this.insertBefore(child, null); }
  insertBefore(child: FakeNode, before: FakeNode | null) {
    child.parentNode?.removeChild(child);
    child.parentNode = this;
    const at = before ? this.childNodes.indexOf(before) : -1;
    if (at < 0) this.childNodes.push(child); else this.childNodes.splice(at, 0, child);
    return child;
  }
  removeChild(child: FakeNode) {
    this.childNodes.splice(this.childNodes.indexOf(child), 1);
    child.parentNode = null;
    return child;
  }
  addEventListener() {}
  removeEventListener() {}
}

class FakeText extends FakeNode {
  nodeValue: string;
  constructor(value: string) { super(3, "#text"); this.nodeValue = value; }
  override get textContent() { return this.nodeValue; }
  override set textContent(value: string) { this.nodeValue = value; }
  get data() { return this.nodeValue; }
  set data(value: string) { this.nodeValue = value; }
}

class FakeElement extends FakeNode {
  tagName: string;
  namespaceURI = "http://www.w3.org/1999/xhtml";
  style: Record<string, string> = {};
  attributes = new Map<string, string>();
  constructor(tag: string) { super(1, tag.toUpperCase()); this.tagName = tag.toUpperCase(); }
  setAttribute(name: string, value: unknown) { this.attributes.set(name, String(value)); }
  getAttribute(name: string) { return this.attributes.get(name) ?? null; }
  hasAttribute(name: string) { return this.attributes.has(name); }
  removeAttribute(name: string) { this.attributes.delete(name); }
}

const fakeDocument = Object.assign(new FakeNode(9, "#document"), {
  activeElement: null,
  createElement: (tag: string) => Object.assign(new FakeElement(tag), { ownerDocument: fakeDocument }),
  createTextNode: (value: string) => Object.assign(new FakeText(value), { ownerDocument: fakeDocument }),
});
Object.assign(fakeDocument, { documentElement: fakeDocument.createElement("html"), body: fakeDocument.createElement("body") });

const browser = globalThis as typeof globalThis & Record<string, unknown>;
browser.window = globalThis;
browser.document = fakeDocument;
browser.HTMLIFrameElement = class {};
browser.IS_REACT_ACT_ENVIRONMENT = true;

export function setLocation(href: string) {
  const url = new URL(href);
  browser.location = { href: url.href, origin: url.origin, pathname: url.pathname, replace() {} };
}

export function container() {
  return fakeDocument.createElement("div");
}
