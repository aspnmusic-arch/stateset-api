"""Uso: python integrar_magaji.py RUTA_MAGAJI [--aplicar]. Ejecutar desde la raíz de StateSet."""
import argparse
import subprocess
from pathlib import Path

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('magaji', type=Path)
    parser.add_argument('--aplicar', action='store_true')
    args = parser.parse_args()
    jobs = [(Path.cwd(), SERVER), (args.magaji.resolve(), CLIENT)]
    for folder, patch in jobs:
        subprocess.run(['git', 'apply', '--check', '-'], cwd=folder, input=patch.encode(), check=True)
    print('Ambos parches son compatibles.')
    if args.aplicar:
        for folder, patch in jobs:
            subprocess.run(['git', 'apply', '-'], cwd=folder, input=patch.encode(), check=True)
        print('Cambios aplicados. Compila y prueba antes de utilizar.')
    print(GUIDE)

SERVER = r"""--- a/src/handlers/inventory.rs
+++ b/src/handlers/inventory.rs
@@ -1,3 +1,4 @@
+// Modified for MAGAJI: expose and enforce version checks on stock updates.
 use crate::errors::ServiceError;
 use crate::services::inventory::{
     AdjustInventoryCommand, InventoryService, InventorySnapshot, LocationBalance,
@@ -57,6 +58,7 @@
     }]
 }))]
 pub struct InventoryItem {
+    pub magaji_version_check: bool,
     /// Internal inventory item ID
     #[schema(example = 12345)]
     pub inventory_item_id: i64,
@@ -509,7 +511,7 @@
                     location_id: payload.location_id,
                     quantity_delta: delta,
                     reason: payload.reason.clone().or(Some("ADJUSTMENT".to_string())),
-                    expected_version: None, // Optimistic locking version passed via If-Match header
+                    expected_version: Some(payload.expected_version.unwrap_or(balance.version)),
                 })
                 .await?;
         }
@@ -773,6 +775,7 @@
 
 fn snapshot_to_api_item(snapshot: InventorySnapshot) -> InventoryItem {
     InventoryItem {
+        magaji_version_check: true,
         inventory_item_id: snapshot.inventory_item_id,
         item_number: snapshot.item_number,
         description: snapshot.description,
"""
CLIENT = r"""diff --git a/src-tauri/src/lib.rs b/src-tauri/src/lib.rs
index a4b91ba..76dcb69 100644
--- a/src-tauri/src/lib.rs
+++ b/src-tauri/src/lib.rs
@@ -1,3 +1,5 @@
+// Modificado para integrar StateSet con MAGAJI.
+mod stateset;
 // Learn more about Tauri commands at https://tauri.app/develop/calling-rust/
 
 mod printing;
@@ -48,6 +50,8 @@ pub fn run() {
         .plugin(tauri_plugin_fs::init())
 
         .invoke_handler(tauri::generate_handler![
+            stateset::consultar,
+            stateset::publicar,
             imprimir_raw,
             listar_impresoras,
             ocr::ejecutar_rapidocr,
diff --git a/src-tauri/src/stateset.rs b/src-tauri/src/stateset.rs
new file mode 100644
index 0000000..d957f5e
--- /dev/null
+++ b/src-tauri/src/stateset.rs
@@ -0,0 +1,97 @@
+use reqwest::{Client, Method, Url};
+use serde_json::{json, Value};
+use std::{env, time::Duration};
+
+fn config(key: &str) -> Result<i32, String> {
+    env::var(key)
+        .ok()
+        .and_then(|v| v.parse().ok())
+        .filter(|v| *v > 0)
+        .ok_or_else(|| format!("Configura {key}"))
+}
+
+async fn api(id: i64, body: Option<Value>) -> Result<Value, String> {
+    if id <= 0 {
+        return Err("ID inválido".into());
+    }
+    let base = env::var("STATESET_URL").map_err(|_| "Falta STATESET_URL")?;
+    let mut url = Url::parse(&base).map_err(|_| "URL inválida")?;
+    if !(url.scheme() == "https" || (url.scheme() == "http" && url.host_str() == Some("127.0.0.1")))
+        || !url.username().is_empty()
+        || url.password().is_some()
+        || url.path() != "/"
+        || url.query().is_some()
+        || url.fragment().is_some()
+    {
+        return Err("Usa un origen HTTPS o http://127.0.0.1 con puerto".into());
+    }
+    url.set_path(&format!("/api/v1/inventory/{id}"));
+    let token = env::var("STATESET_TOKEN").map_err(|_| "Falta STATESET_TOKEN")?;
+    let client = Client::builder()
+        .redirect(reqwest::redirect::Policy::none())
+        .timeout(Duration::from_secs(12))
+        .build()
+        .map_err(|_| "Error de cliente")?;
+    let mut req = client
+        .request(
+            if body.is_some() {
+                Method::PUT
+            } else {
+                Method::GET
+            },
+            url,
+        )
+        .bearer_auth(token);
+    if let Some(value) = body {
+        req = req.json(&value)
+    }
+    let res = req
+        .send()
+        .await
+        .map_err(|_| "Sin respuesta. Consulta antes de repetir.")?;
+    if !res.status().is_success() {
+        return Err(format!(
+            "StateSet HTTP {}. Vuelve a consultar.",
+            res.status()
+        ));
+    }
+    let value: Value = res.json().await.map_err(|_| "Respuesta inválida")?;
+    let item = &value["data"];
+    if item["inventory_item_id"] != id || item["organization_id"] != config("STATESET_ORG")? {
+        return Err("Revisa ID y organización".into());
+    }
+    Ok(item.clone())
+}
+
+#[tauri::command]
+pub async fn consultar(id: i64) -> Result<Value, String> {
+    let loc = config("STATESET_LOCATION")?;
+    let item = api(id, None).await?;
+    let row = item["locations"]
+        .as_array()
+        .and_then(|rows| rows.iter().find(|r| r["location_id"] == loc))
+        .ok_or("Ubicación sin saldo")?;
+    Ok(
+        json!({"protected":item["magaji_version_check"]==true,"sku":item["item_number"],"location":loc,"org":item["organization_id"],"stock":row["quantities"]["on_hand"],"reserved":row["quantities"]["allocated"],"version":row["version"]}),
+    )
+}
+
+#[tauri::command]
+pub async fn publicar(id: i64, preview: Value, stock: i64) -> Result<(), String> {
+    let current = consultar(id).await?;
+    if current["protected"] != true {
+        return Err("Servidor sin parche".into());
+    }
+    if preview != current || stock < 0 || !current["version"].is_i64() {
+        return Err("Saldo o versión cambió. Consulta de nuevo.".into());
+    }
+    let reserved = current["reserved"]
+        .as_str()
+        .and_then(|s| s.parse::<f64>().ok())
+        .ok_or("Reserva inválida")?;
+    if !reserved.is_finite() || reserved < 0.0 || (stock as f64) < reserved {
+        return Err("Revisa las reservas".into());
+    }
+    api(id,Some(json!({"location_id":current["location"],"expected_version":current["version"],"on_hand":stock,"reason":"MAGAJI - conteo manual"}))).await?;
+    Ok(())
+}
diff --git a/src/App.tsx b/src/App.tsx
index fc7e431..b106175 100644
--- a/src/App.tsx
+++ b/src/App.tsx
@@ -1,3 +1,5 @@
+// Modificado para integrar StateSet con MAGAJI.
+import StateSet from './StateSet';
 import { useEffect, useState, useCallback } from 'react';
 import { initDB } from './database/db';
 import { verificarRespaldoAutomatico } from './services/backup';
@@ -121,7 +123,7 @@ function App() {
             } />
             <Route path="/productos" element={<Productos />} />
             <Route path="/etiquetas" element={<Etiquetas />} />
-            <Route path="/inventario" element={<Inventario />} />
+            <Route path="/inventario" element={<><StateSet /><Inventario /></>} />
             <Route path="/clientes" element={<Clientes />} />
             <Route path="/configuracion" element={<Configuracion />} />
             <Route path="/reportes" element={<Reportes />} />
diff --git a/src/StateSet.tsx b/src/StateSet.tsx
new file mode 100644
index 0000000..8ef2ec4
--- /dev/null
+++ b/src/StateSet.tsx
@@ -0,0 +1,59 @@
+import { useState } from 'react';
+import { invoke } from '@tauri-apps/api/core';
+import { buscarProductoPorCodigo } from './database/db';
+
+type Balance = {
+  sku: string; stock: string; reserved: string; version: number;
+  org: number; location: number; protected: boolean;
+};
+
+export default function StateSet() {
+  const [input, setInput] = useState('');
+  const [busy, setBusy] = useState(false);
+  const [message, setMessage] = useState('');
+  const [view, setView] = useState<{ remote: Balance; local: number; name: string }>();
+  const id = Number(input);
+
+  async function run(save: boolean) {
+    setBusy(true);
+    setMessage('');
+    setView(undefined);
+    try {
+      if (!Number.isSafeInteger(id) || id < 1) throw Error('ID de inventario inválido');
+      if (save && view) {
+        const product = await buscarProductoPorCodigo(view.remote.sku);
+        if (product?.stock !== view.local) throw Error('Cambió el stock local. Consulta de nuevo.');
+        await invoke('publicar', { id, preview: view.remote, stock: view.local });
+        setMessage('Actualización aceptada.');
+      }
+      const remote = await invoke<Balance>('consultar', { id });
+      const product = await buscarProductoPorCodigo(remote.sku);
+      if (!product) throw Error('Sin código de barras local para ' + remote.sku);
+      setView({ remote, local: product.stock, name: product.nombre });
+    } catch (e) {
+      setMessage(String(e) + (save ? ' Verifica el saldo antes de repetir.' : ''));
+    } finally {
+      setBusy(false);
+    }
+  }
+
+  return <details style={{padding: 12, flexShrink: 0}}>
+    <summary style={{cursor:'pointer'}}>StateSet · Comparar existencias</summary>
+    <form onSubmit={e => { e.preventDefault(); if (!busy) void run(false); }}>
+      <label>ID interno en StateSet <input required pattern="[0-9]+" disabled={busy}
+        value={input} onChange={e => { setInput(e.target.value); setView(undefined); setMessage(''); }}/>
+      </label>
+      <button disabled={busy}>{busy ? 'Consultando…' : 'Consultar'}</button>
+    </form>
+    <div role="status">{message}</div>
+    {view && <div>
+      <strong>{view.name} · {view.remote.sku}</strong>
+      <p>Organización {view.remote.org} · Ubicación {view.remote.location} · Versión {view.remote.version}</p>
+      <p>MAGAJI {view.local} · StateSet {view.remote.stock} · Reservado {view.remote.reserved}</p>
+      {!view.remote.protected ? <p>Solo lectura. Falta el parche de StateSet.</p> :
+        <button disabled={busy || !Number.isSafeInteger(view.local) || view.local < 0 ||
+          Number(view.remote.stock) === view.local || view.local < Number(view.remote.reserved)}
+          onClick={() => void run(true)}>Reemplazar saldo de esta ubicación con {view.local} unidades</button>}
+    </div>}
+  </details>;
+}
"""
GUIDE = r"""# StateSet + MAGAJI | Integración experimental
Cambios para https://github.com/stateset/stateset-api y https://github.com/LasciaStare/MAGAJI (1.2.8). Conserva las licencias de los proyectos. No incluye ejecutables ni el código completo.
## Preparación
Usa copias limpias con finales de línea LF. En StateSet aplica git apply --check ../server.patch y después git apply ../server.patch. En MAGAJI repite con client.patch. Si falla la comprobación, revisa la versión antes de aplicar. Compila según los README originales. Ejecuta cargo check en StateSet y en src-tauri y npm run build en MAGAJI. Revisa los scripts antes de instalar dependencias.
## Configuración
Usa una instancia de prueba aislada y una copia de la base local. En el proceso de MAGAJI define STATESET_URL (origen HTTPS sin ruta o http://127.0.0.1 con puerto), STATESET_ORG y STATESET_LOCATION (enteros positivos) y STATESET_TOKEN (JWT sin prefijo Bearer, de corta duración y con permisos mínimos). No guardes secretos en Git. Quien controla la sesión de escritorio puede usar los permisos del token. El inicio de sesión de MAGAJI sigue siendo independiente.
## Prueba manual
En Inventario abre StateSet. Introduce el ID interno del artículo remoto. Su item_number debe coincidir exactamente con codigo_barras. Usa una ubicación que corresponda al total de la tienda y unidades equivalentes. Compara 10 unidades remotas con 8 locales. Confirma el reemplazo y verifica 8 en ambos. Repite la consulta y comprueba que no ofrece volver a aplicar. Cambia el saldo remoto desde otra sesión antes de confirmar y verifica el rechazo. Prueba una reserva superior al stock local y el modo de consulta con servidor sin parche.
## Alcance
Actualización manual de MAGAJI hacia StateSet para artículos existentes. No modifica SQLite, no crea artículos, no sincroniza ventas ni devuelve cambios a la tienda. El servidor aplica la versión al ajuste de existencias. El cliente comprueba reservas y vuelve a leer el stock antes del envío. No hay transacción distribuida. Evita ventas simultáneas durante el conteo. Ante un error consulta ambos saldos. No usar en producción sin compilar, probar y revisar permisos.
"""
if __name__ == '__main__':
    main()
