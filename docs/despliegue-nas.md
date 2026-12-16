# Desplegar vtshow v2 en el NAS, junto al sistema actual

vtshow v2 corre como un proyecto de Compose aparte (`vtshow-v2`): no toca los
contenedores, redes ni datasets del sistema actual (7r5/vtshow).

## Puertos (sin choques)

| Servicio | Puerto en el NAS | Nota |
|---|---|---|
| `nucleo` (API) | 8770 (`VTSHOW_PUERTO`) | solo tailnet/LAN, nunca por el túnel. Si el sistema actual ya usa 8770, cambia el valor |
| `mcp` | 127.0.0.1:8781 (`VTSHOW_MCP_PUERTO`) | solo local al NAS; el túnel llega aquí. **8771 es del Cerebro actual y no se usa** |

Antes de levantar: `ss -ltn | grep -E ':(8770|8781)\b'` debe salir vacío.

## Pasos

1. **Datasets nuevos** (propios, no los del sistema actual): `<pool>/vtshow-v2/datos` y `<pool>/vtshow-v2/respaldos`.
2. **Código**: clona `7r5/vtshow-v2` en el NAS y `cp despliegue/.env.ejemplo despliegue/.env`; pon las dos rutas (y los puertos si hace falta).
3. **Levantar**: `docker compose -f despliegue/compose.yaml --env-file despliegue/.env up -d --build` (sin `--profile tunel`: solo `nucleo`, `mcp` y `respaldo`).
4. **Alta y token** (el token se muestra una sola vez; guárdalo en tu gestor de secretos, nunca en el chat ni el repo):
   ```bash
   docker compose -f despliegue/compose.yaml exec nucleo vtshow personaje alta pixela
   docker compose -f despliegue/compose.yaml exec nucleo vtshow token nuevo --cliente muse --personaje pixela
   docker compose -f despliegue/compose.yaml restart nucleo   # lee tokens.yaml al arrancar
   ```
5. **Probar en local**: `curl http://127.0.0.1:8781/salud` → `{"ok": true…}`; sin token, `/mcp` responde 401.
6. **Publicar** con tu cloudflared actual (recomendado, ver abajo).
7. **Probar por fuera**: `curl -i https://<host>/mcp` debe dar 401 (no 404 ni 502). Luego registra el conector en Muse con `https://<host>/mcp` y el token.

## Túnel: reusar tu cloudflared (recomendado)

Un hostname nuevo en el túnel que ya corre evita un segundo contenedor, un segundo token y otra cosa que vigilar.
En Cloudflare Zero Trust → Networks → Tunnels → tu túnel → *Public hostname* → agregar:
`<host nuevo>` → servicio `HTTP` → `http://<IP del NAS>:8781` (o `http://127.0.0.1:8781` si ese cloudflared usa red del host).
Muse exige HTTPS en 443 y URL fija sin redirecciones: Cloudflare lo da por defecto; no actives redirecciones en ese hostname.
No toca los hostnames que ya tienes.

Alternativa (túnel propio): pon `CLOUDFLARE_TUNNEL_TOKEN` en `.env` y agrega `--profile tunel` al `up`; ahí el servicio es `http://mcp:8771`.

## Revertir

`docker compose -f despliegue/compose.yaml down` quita v2 sin tocar nada del sistema actual (los datos quedan en sus datasets). Borra el hostname nuevo del túnel para quitar la publicación.
