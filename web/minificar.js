// Uso: node minificar.js <css|js> <entrada> <salida>
const fs = require("fs");
const [tipo, ent, sal] = process.argv.slice(2);
const src = fs.readFileSync(ent, "utf8");
(async () => {
  let out;
  if (tipo === "css") out = require("csso").minify(src, { restructure: false }).css;
  else {
    const r = await require("terser").minify(src, {
      ecma: 2017, compress: { passes: 2, drop_console: false }, mangle: true,
      format: { comments: false, ascii_only: false } });
    out = r.code;
  }
  fs.writeFileSync(sal, out);
})().catch(e => { console.error(e); process.exit(1); });
