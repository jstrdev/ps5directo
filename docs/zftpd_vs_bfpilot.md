# zftpd frente a ftpsrv/BFpilot: qué hace cada uno en PS5 Directo (4/12/2026)

Resumen de lo comprobado en el código (no son mediciones nuevas en consola).

## Qué es cada cosa
| Programa | Puerto | Para qué lo usa PS5 Directo |
|---|---|---|
| ftpsrv | 2121 (FTP) | TODO el envío PC/móvil → PS5 (un STOR por archivo, modo normal «A la PS5») |
| BFpilot | 5905 | Descomprimir en la consola, medir espacio, copiar entre discos |
| zftpd | 8888 (web/API HTTP) | Solo: (1) «La PS5 lo baja sola», (2) avisos en pantalla, abrir/instalar .pkg, estadísticas |

Conclusión técnica: **PS5 Directo nunca envía archivos a través de zftpd**. Búferes, modo pasivo y escritura de
archivos del envío son los de ftpsrv, igual en PC y en el móvil. No hay nada que comparar «zftpd frente a BFpilot»
en el envío: son dos vías distintas.

## Por qué ADN ve cosas distintas
- «A la PS5» / «En la PS5 (BFpilot)»: el PC (o el móvil) descarga el enlace y lo manda por FTP a ftpsrv. Su registro en PC:
  53 MB/s, 100 % enviando, 0 % esperando a la descarga. El motor funciona.
- «La PS5 lo baja sola»: la consola descarga ella sola con zftpd. La velocidad que se ve es la que informa zftpd
  (`speed` de su API), es decir, la de la propia consola; no interviene el PC ni el móvil.
- «Usar sin PC (en este móvil)»: el móvil ejecuta el MISMO motor que el PC (android/…/ps5d_boot.py). Puede usar
  ftpsrv y BFpilot igual que el PC con «A la PS5». El móvil recibe y reenvía por la misma Wi-Fi, así que su techo es
  la Wi-Fi del móvil (banda 2,4 GHz o 5 GHz), no el motor.
- El error «zftpd no está en marcha»: la app lo prueba pidiendo http://IP:8888/api/status desde el equipo donde
  corre el motor (aquí el móvil) con 3 s de espera. Si zftpd está en marcha pero ese equipo no llega al puerto 8888
  (otra versión de zftpd, red/AP con aislamiento de clientes, etc.) sale ese error. Sin datos reales no se cambia
  la detección.

## Cambios hechos hoy (solo textos, sin tocar el motor)
- La ayuda de «La PS5 lo baja sola» explica que va a la velocidad de la consola y remite a «A la PS5».
- El error de zftpd ahora dice el puerto y ofrece «A la PS5» como alternativa que no necesita zftpd.
- «La PS5 lo baja sola» (zftpd) y «Enviar tal cual (.pkg)» (FTP a ftpsrv con comprobación SHA-256 a la carpeta elegida)
  son cosas distintas; la ayuda de cada una lo dice.

## Pendiente (necesita datos de ADN)
1. Que repita desde el móvil con «A la PS5» (no «La PS5 lo baja sola») en 5 GHz y pase el registro 📊/📤.
2. Si vuelve a salir «zftpd no está en marcha» con zftpd abierto: abrir http://IP_PS5:8888/api/status en el navegador
   del móvil y comprobar si responde. Con eso se decide si hace falta una detección más tolerante.
3. Autodetección del servidor «más adecuado»: no hay duplicidad real que resolver (cada programa tiene un papel
   distinto), así que no se añade lógica de elección sin evidencia.
