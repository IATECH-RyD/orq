// A very small DOM, enough for the web client's pure renderers (md.js, code.js, dom.js `h`) to run under Node:
// elements, text, fragments, classes and attributes. It refuses what the client must never do (`innerHTML`,
// `outerHTML`, `insertAdjacentHTML`), so a test fails if a renderer ever reaches for them, and it records every
// address an element is given (`src`, `href`, `srcset`…), so a test can say nothing points at the network.

export class FakeNode {
  parentNode: FakeElement | FakeFragment | null = null;
  nodeType = 0;
  remove() {
    if (this.parentNode) this.parentNode.childNodes = this.parentNode.childNodes.filter((n) => n !== this);
    this.parentNode = null;
  }
  get textContent(): string {
    return "";
  }
}

export class FakeText extends FakeNode {
  data: string;
  constructor(data: string) {
    super();
    this.nodeType = 3;
    this.data = data;
  }
  get textContent() {
    return this.data;
  }
  set textContent(value: string) {
    this.data = String(value);
  }
}

class Parent extends FakeNode {
  childNodes: FakeNode[] = [];
  append(...kids: (FakeNode | string)[]) {
    for (const kid of kids) {
      const node = typeof kid === "string" ? new FakeText(kid) : kid;
      if (node instanceof FakeFragment) {
        for (const n of [...node.childNodes]) this.append(n);
        node.childNodes = [];
        continue;
      }
      node.remove();
      node.parentNode = this as unknown as FakeElement;
      this.childNodes.push(node);
    }
  }
  appendChild(node: FakeNode) {
    this.append(node);
    return node;
  }
  prepend(...kids: (FakeNode | string)[]) {
    const rest = this.childNodes;
    this.childNodes = [];
    this.append(...kids);
    this.childNodes.push(...rest);
  }
  replaceChildren(...kids: (FakeNode | string)[]) {
    for (const n of this.childNodes) n.parentNode = null;
    this.childNodes = [];
    this.append(...kids);
  }
  get firstChild() {
    return this.childNodes[0] ?? null;
  }
  get lastChild() {
    return this.childNodes[this.childNodes.length - 1] ?? null;
  }
  get children(): FakeElement[] {
    return this.childNodes.filter((n): n is FakeElement => n instanceof FakeElement);
  }
  get textContent(): string {
    return this.childNodes.map((n) => n.textContent).join("");
  }
  set textContent(value: string) {
    this.replaceChildren();
    if (value !== "") this.append(new FakeText(String(value)));
  }
}

export class FakeFragment extends Parent {
  constructor() {
    super();
    this.nodeType = 11;
  }
}

/** Every address given to an element, as `tag attribute value`. */
export const addresses: string[] = [];
const URLISH = new Set(["src", "href", "srcset", "poster", "action", "formaction", "data", "background"]);

/** An element's attributes: kept by name, and walked as a browser's are (`{name, value}`, as `[...el.attributes]`). */
class Attrs extends Map<string, string> {
  *[Symbol.iterator](): IterableIterator<any> {
    for (const [name, value] of this.entries()) yield { name, value };
  }
}

export class FakeElement extends Parent {
  tagName: string;
  localName: string;
  namespaceURI: string | null;
  attributes = new Attrs();
  dataset: Record<string, string> = {};
  listeners: Record<string, unknown[]> = {};
  style = { props: new Map<string, string>(), setProperty(k: string, v: string) { this.props.set(k, v); } };
  constructor(tag: string, ns: string | null = null) {
    super();
    this.nodeType = 1;
    this.localName = tag.toLowerCase();
    this.tagName = tag.toUpperCase();
    this.namespaceURI = ns;
    // the properties dom.js sets directly (`el[key] = value`) that carry an address
    for (const name of ["src", "href"]) {
      Object.defineProperty(this, name, {
        get: () => this.attributes.get(name) ?? "",
        set: (v: string) => this.setAttribute(name, v),
        enumerable: true,
      });
    }
  }
  get className() {
    return this.attributes.get("class") ?? "";
  }
  set className(value: string) {
    this.attributes.set("class", String(value));
  }
  get classList() {
    const el = this;
    const list = () => el.className.split(/\s+/).filter(Boolean);
    return {
      contains: (c: string) => list().includes(c),
      add: (...cs: string[]) => { el.className = [...new Set([...list(), ...cs])].join(" "); },
      remove: (...cs: string[]) => { el.className = list().filter((x) => !cs.includes(x)).join(" "); },
      toggle: (c: string, on?: boolean) => {
        const has = list().includes(c);
        const want = on === undefined ? !has : !!on;
        if (want && !has) el.className = [...list(), c].join(" ");
        if (!want && has) el.className = list().filter((x) => x !== c).join(" ");
        return want;
      },
    };
  }
  setAttribute(name: string, value: string) {
    const key = name.toLowerCase();
    if (/^on/.test(key) || key === "srcdoc") throw new Error("atributo prohibido en una prueba: " + name);
    if (URLISH.has(key)) addresses.push(`${this.localName} ${key} ${value}`);
    this.attributes.set(key, String(value));
  }
  getAttribute(name: string) {
    return this.attributes.get(name.toLowerCase()) ?? null;
  }
  hasAttribute(name: string) {
    return this.attributes.has(name.toLowerCase());
  }
  removeAttribute(name: string) {
    this.attributes.delete(name.toLowerCase());
  }
  addEventListener(name: string, fn: unknown) {
    (this.listeners[name] ||= []).push(fn);
  }
  replaceWith(node: FakeNode) {
    const parent = this.parentNode;
    if (!parent) return;
    const at = parent.childNodes.indexOf(this);
    node.remove();
    node.parentNode = parent;
    parent.childNodes.splice(at, 1, node);
    this.parentNode = null;
  }
  set innerHTML(_v: string) {
    throw new Error("innerHTML: el cliente nunca interpreta HTML");
  }
  set outerHTML(_v: string) {
    throw new Error("outerHTML: el cliente nunca interpreta HTML");
  }
  insertAdjacentHTML() {
    throw new Error("insertAdjacentHTML: el cliente nunca interpreta HTML");
  }
}

/** Put the fake DOM where the client's modules look for it. */
export function install() {
  const g = globalThis as Record<string, unknown>;
  g.Node = FakeNode;
  g.Element = FakeElement;
  g.document = {
    createElement: (tag: string) => new FakeElement(tag),
    createElementNS: (ns: string, tag: string) => new FakeElement(tag, ns),
    createTextNode: (text: string) => new FakeText(text),
    createDocumentFragment: () => new FakeFragment(),
    body: new FakeElement("body"),
  };
}

/** Every element under `root`, depth first. */
export function elements(root: FakeNode): FakeElement[] {
  const out: FakeElement[] = [];
  const walk = (n: FakeNode) => {
    if (n instanceof FakeElement) out.push(n);
    if (n instanceof Parent) for (const k of n.childNodes) walk(k);
  };
  walk(root);
  return out;
}

export const byClass = (root: FakeNode, cls: string) => elements(root).filter((e) => e.classList.contains(cls));
export const byTag = (root: FakeNode, tag: string) => elements(root).filter((e) => e.localName === tag);
