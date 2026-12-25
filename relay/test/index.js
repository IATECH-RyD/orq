// `node --test relay/test/` hands Node the folder itself, and Node runs a folder through its index.js:
// this is that file. (`bun test` finds the *.test.ts files by itself and never reads this one.)
import "./config.test.ts";
import "./store.test.ts";
import "./home.test.ts";
import "./push.test.ts";
import "./limits.test.ts";
import "./files.test.ts";
import "./apk.test.ts";
import "./core.test.ts";
import "./door.test.ts";
import "./http.test.ts";
import "./server.test.ts";
import "./wake.test.ts";
import "./web-artefactos.test.ts";
import "./web-md.test.ts";
import "./web-auditoria.test.ts";
import "./web-telefono.test.ts";
import "./web-actividad.test.ts";
import "./web-foto.test.ts";
import "./web-flecos.test.ts";
