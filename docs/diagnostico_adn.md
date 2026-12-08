# Diagnóstico de rendimiento de PS5 Directo 3.0.2

## Captura para ADN

Cierra PS5 Directo, extrae el ZIP portable en otra carpeta y abre «Iniciar PS5 Directo.bat». Activa «Modo diagnóstico de velocidad» en Ajustes › Avanzado y realiza un envío habitual. Si la velocidad cae, deja grabar dos minutos, pulsa Pausar, espera a que el trabajo quede en pausa, pulsa Reanudar y deja grabar otros dos minutos. Al terminar o al volver a pausar, da al informe unos 30 segundos para aparecer. Comparte las parejas CSV e informe TXT de la sesión, junto con la hora aproximada de la caída y qué equipos usaban Wi-Fi. Si hubo dos parejas, comparte ambas. El identificador de trabajo permite relacionarlas. El informe de velocidad lleva marcas seleccionadas y omite el registro general y el dominio del enlace.

## Cómo interpretar las muestras

| Hipótesis | Qué buscar alrededor de la caída y de la reanudación |
|---|---|
| Pérdidas TCP | Incrementos de retransmisiones o timeouts en ese intervalo, caída de cwnd por debajo de sndwnd y recuperación al volver a crecer cwnd. Los contadores son por conexión, así que hay que vigilar las reaperturas y los reinicios. |
| Contención Wi-Fi o colas | Subida simultánea de ping y RTT TCP con tráfico HTTP activo. Contrastar la descarga, la tasa de enlace, el canal y las retransmisiones. La tasa negociada no mide la ocupación del canal. |
| Receptor FTP o almacenamiento | FTP ocupado y fragmentos listos. Buscar contracción sostenida de sndwnd o falta de avance de los bytes enviados. Contrastar con envío aislado y, si es posible, otra ruta o destino de almacenamiento. |
| Origen HTTP u otros factores | Si sube la espera de descarga, falta el fragmento de cabecera o cae el número de conexiones permitidas, mirar el origen y sus renovaciones. Si el ping sube sin que cambie el tráfico de la app, contrastar con tráfico ajeno o cambios de enlace. |

El CSV ya registra ping, mínimo RTT TCP, cwnd, sndwnd, bytes en vuelo, retransmisiones, timeouts, trozos listos y su cabecera, CPU y contadores de reaperturas y renovaciones. En Windows intenta obtener señal Wi-Fi, canal y tasas de enlace. El mínimo TCP observado no equivale a una medición en reposo. Un ping previo corto fuera de la transferencia y un botón «Marcar ahora» serían las siguientes incorporaciones de bajo riesgo. Para el adaptador y los cambios de punto de acceso basta un tipo de interfaz y un contador de cambios. Evitar SSID, BSSID, MAC y nombres personalizados del adaptador.

Una reapertura basada en TCP debería exigir una degradación sostenida respecto a la misma sesión, fragmentos listos y una firma ligada a esa conexión. Puede comparar cwnd, sndwnd y el RTT con el ping, y confirmar el beneficio después de un único cambio. Reabrir porque sube el RTT también actuaría sobre colas compartidas y podría perder rendimiento. Queda pendiente una captura de ADN que reproduzca la caída.

## FTP paralelo

La sonda ofrece seis rondas en orden 1, 2, 4, 4, 2 y 1, con el mismo volumen total por ronda. Guarda un CSV independiente por conexión y muestra el caudal agregado, incluyendo aperturas y limpieza. Usa archivos remotos independientes y el protocolo habitual de confirmación de tamaño y borrado. El espacio se comprueba por BFpilot, o con la lectura que confirme el usuario desde la consola si BFpilot no está activo.

```powershell
Set-Location 'C:\Users\danni\Documents\GitHub\ps5directo'
python .\tools\speedprobe.py 192.168.31.56 --port 2121 --compare-parallel --size-mib 512 --piece 1m --sndbuf 4m
```

En la revisión, el FTP de la consola y BFpilot agotaron el tiempo de espera. No se escribieron archivos de pruebas paralelas en la PS5. La compatibilidad y la limpieza se probaron con un servidor local. Si hay una mejora repetible, todavía hará falta comprobar cómo podría aplicarse a un PKG único sin perder integridad. Estas rondas no prueban escritura concurrente sobre un mismo archivo.

## Regulación actual de descarga

El descargador por rangos limita qué trozos puede empezar en función del siguiente trozo requerido y de la ventana en memoria. Al llenarse la ventana, los trabajadores dejan de iniciar trozos nuevos hasta que el consumidor avanza. Con 16 trabajadores y un alojamiento limitado, el mínimo de 2 × 16 + 2 explica los 34 trozos observados. El límite de conexiones permitido y el número que trabaja realmente son medidas distintas. Un único trozo de cabecera atrasado aún puede bloquear al consumidor aunque haya otros listos.

La prueba anterior con ocho descargas sintéticas redujo el FTP de 10,89 a 4,54 MB/s y elevó el RTT mediano de 37 a 91 ms. La sonda descarga aunque el FTP tenga datos suficientes. La aplicación sí ejerce contrapresión; por eso el resultado sintético no mide directamente el tiempo total de un trabajo real. Antes de ajustar valores predeterminados, comparar 1, 2, 4 y 8 conexiones y límites de descarga en rondas repetidas, y luego medir el tiempo completo del mismo envío desde un origen estable. Si se ensaya priorización, hacerlo solo cuando haya suficientes trozos listos y aumente el RTT bajo carga, con una referencia de Ethernet antes de generalizar.

## Android y PKG directo

En modo mando, el PC recibe el trabajo y hace la transferencia. En «Usar sin PC», la app ejecuta el mismo motor en el móvil. El backend ya entiende envío en crudo y puede conectar una fuente HTTP con FTP sin guardar previamente un PKG completo en el teléfono. El formulario principal de enlaces no pide ese modo. Con un PKG normal, el flujo ordinario de colocación puede enviar a /data/pkg, a la raíz del USB o a Homebrew en el caso previsto para Kraken. Para el destino exacto que pide ADN falta exponer «Enviar tal cual» para enlaces directos en el formulario común y pasar el destino elegido. La copia del PKG y la capacidad de abrirlo en la consola son pasos distintos.

