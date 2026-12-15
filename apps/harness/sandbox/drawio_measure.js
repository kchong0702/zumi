function zumiRect(rect, origin) {
  return {
    x: rect.left - origin.left,
    y: rect.top - origin.top,
    width: rect.width,
    height: rect.height,
  };
}

function zumiLabelRects(node, origin) {
  const rects = [];
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  for (let text = walker.nextNode(); text != null; text = walker.nextNode()) {
    if (
      text.nodeValue.trim() === "" ||
      text.parentElement.closest("switch > text") != null
    ) {
      continue;
    }
    const range = document.createRange();
    range.selectNodeContents(text);
    for (const rect of range.getClientRects()) {
      if (rect.width > 0 && rect.height > 0) {
        rects.push(zumiRect(rect, origin));
      }
    }
  }
  return rects;
}

function zumiKnownShape(name) {
  return (
    mxCellRenderer.defaultShapes[name] != null ||
    mxStencilRegistry.getStencil(name) != null
  );
}

function zumiMeasure(xml) {
  const result = {
    error: null,
    svg: "",
    boxes: [],
    arrows: [],
    labels: [],
    unknown_shapes: [],
  };
  try {
    const doc = mxUtils.parseXml(xml);
    const root = doc.documentElement;
    if (
      root == null ||
      root.getElementsByTagName("parsererror").length > 0 ||
      root.nodeName === "parsererror"
    ) {
      throw new Error("the XML does not parse");
    }
    if (root.nodeName !== "mxGraphModel") {
      throw new Error(
        "the root element is " + root.nodeName + ", not mxGraphModel",
      );
    }
    const container = document.createElement("div");
    container.id = "zumi-diagram";
    container.style.cssText =
      "position:absolute;left:0;top:0;width:4000px;height:4000px;background:#fff;";
    document.body.appendChild(container);
    const graph = new Graph(container);
    graph.setEnabled(false);
    const model = graph.getModel();
    new mxCodec(doc).decode(root, model);
    graph.refresh();
    const origin = graph.view
      .getDrawPane()
      .ownerSVGElement.getBoundingClientRect();
    const layers = new Set(model.getChildren(model.getRoot()) || []);
    const cells = Object.values(model.cells).filter(
      (cell) => cell !== model.getRoot() && !layers.has(cell),
    );
    for (const cell of cells) {
      const state = graph.view.getState(cell);
      const style = graph.getCellStyle(cell);
      const icons = [style.prIcon, style.resIcon, style.grIcon].filter(
        (name) => name != null && name.includes("."),
      );
      for (const name of [style.shape, ...icons]) {
        if (name != null && !zumiKnownShape(name)) {
          result.unknown_shapes.push({ id: cell.id, name: name });
        }
      }
      if (state == null) {
        continue;
      }
      const parent = layers.has(cell.parent) ? null : cell.parent.id;
      if (model.isEdge(cell)) {
        result.arrows.push({
          id: cell.id,
          parent: parent,
          source: cell.source == null ? null : cell.source.id,
          target: cell.target == null ? null : cell.target.id,
          points: (state.absolutePoints || [])
            .filter((point) => point != null)
            .map((point) => [point.x, point.y]),
        });
      } else if (model.isVertex(cell)) {
        result.boxes.push({
          id: cell.id,
          parent: parent,
          x: state.x,
          y: state.y,
          width: state.width,
          height: state.height,
        });
      }
      if (state.text != null && state.text.node != null) {
        result.labels.push({
          id: cell.id,
          text: (state.text.node.textContent || "").replace(/\s+/g, " ").trim(),
          rects: zumiLabelRects(state.text.node, origin),
        });
      }
    }
    const bounds = graph.getGraphBounds();
    container.style.width = Math.ceil(bounds.x + bounds.width + 10) + "px";
    container.style.height = Math.ceil(bounds.y + bounds.height + 10) + "px";
    const svg = graph.getSvg(null, 1, 10, false, null, true, true);
    const file = mxUtils.createXmlDocument();
    const mxfile = file.createElement("mxfile");
    const diagram = file.createElement("diagram");
    diagram.setAttribute("id", "diagram");
    diagram.setAttribute("name", "Page-1");
    diagram.appendChild(file.importNode(root, true));
    mxfile.appendChild(diagram);
    svg.setAttribute("content", mxUtils.getXml(mxfile));
    result.svg = mxUtils.getXml(svg);
  } catch (error) {
    result.error = String(error && error.message ? error.message : error);
  }
  return result;
}
