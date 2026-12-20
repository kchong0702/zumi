import MathJax from "@mathjax/src";

const input = [];
for await (const chunk of process.stdin) {
  input.push(chunk);
}
await MathJax.init({
  loader: { load: ["input/tex"] },
  tex: {
    packages: { "[-]": ["noundefined"] },
    require: { allow: { noerrors: false, noundefined: false } },
    formatError(jax, error) {
      throw error;
    },
  },
});
const { mathjax } = MathJax._.mathjax;
const { TeX } = MathJax._.input.tex_ts;
const { STATE } = MathJax._.core.MathItem;
const errors = [];
for (const [latex, display] of JSON.parse(Buffer.concat(input).toString())) {
  try {
    await mathjax
      .document("", { InputJax: new TeX(MathJax.config.tex) })
      .convertPromise(latex, { display, end: STATE.CONVERT });
    errors.push(null);
  } catch (error) {
    errors.push(error.message);
  }
}
process.stdout.write(JSON.stringify(errors));
