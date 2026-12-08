# Rendimiento de PS5 Directo 3.0.2

## Alcance y entorno

Auditoría y cambios realizados sobre la copia local de 3.0.2, que ya contenía cambios sin commit. Windows y Python 3.15. Las pruebas de navegador usaron Chromium headless, un perfil temporal y un servidor HTTP local. Las transferencias usaron pyftpdlib en el mismo PC y pausas controladas de 8 ms por bloque de 1 MiB. No se usaron una PS5, Wi-Fi real ni servicios externos en las mediciones de esta auditoría.

## Causas confirmadas y cambios

- **Descubrir esperaba fuentes secundarias.** La petición original se completaba después de RecompStore, FTP, escena, comprobaciones de puertos y versiones por aplicación. El catálogo del proyecto ya iniciaba su actualización en segundo plano. La interfaz ahora pide primero una vista de los datos disponibles y luego la actualización completa. Las comprobaciones de versiones usan hasta tres hilos por consulta y comparten el trabajo en curso por repositorio. La caché de versiones guarda hasta 512 entradas y conserva el último valor válido. Un fallo sin datos nuevos pospone el siguiente intento durante un minuto.
- **Un estado de instalación antiguo podía provocar otro FTP con la consola apagada.** La disponibilidad actual se comprueba por separado; los títulos conocidos se conservan temporalmente solo para la misma identidad de conexión. La lectura del archivo de versiones locales se hace una vez por lista.
- **Las peticiones duplicadas de arte podían iniciar ocho descargas para una imagen.** Ahora comparten el resultado en curso. Hay hasta ocho descargas de arte totales y hasta cuatro trabajos de precarga. Se eliminó el veto de diez minutos por un error aislado del dominio. Se comprueban cabeceras de imagen antes de guardar o usar la caché. Los datos válidos vencidos se pueden recuperar ante un fallo. La caché se recorta periódicamente hacia 256 MiB según la antigüedad de los archivos.
- **Las portadas de consola repetían conexiones y escrituras.** Se agrupan las solicitudes equivalentes y se permiten dos lecturas FTP de portada a la vez. También se comparte la lectura del índice de Biblioteca y se incluye la identidad de conexión en las claves de portadas consultadas por ruta. Las portadas por Title ID siguen siendo metadatos locales compartidos. El escaneo de Biblioteca ya reutilizaba una sesión FTP y se ejecutaba en segundo plano.
- **La vista podía aplicar una respuesta obsoleta.** Descubrir y el sondeo de Biblioteca ignoran respuestas anteriores a la aplicada. Descubrir evita volver a pintar si no cambian sus tarjetas ni su estado; las imágenes de Descubrir tienen un reintento antes de volver al degradado.

## Mediciones de carga

Diez repeticiones por variante salvo cuando se indica otra cosa. Para el p95 se usa rango más próximo. Con diez muestras coincide con el máximo. Las cifras de backend excluyen HTTP local y pintado.

| Escenario | Antes, mediana / p95 | Después, mediana / p95 |
| --- | ---: | ---: |
| 59 tarjetas sin consola, con 100 ms simulados en RecompStore | 104,82 / 105,73 ms | 0,47 / 0,51 ms para la primera respuesta |
| Actualización completa del mismo escenario | 104,82 / 105,73 ms | 101,11 / 101,71 ms |
| Ocho aplicaciones instaladas, 30 ms simulados por consulta de versión | 247,73 / 248,30 ms | 92,25 / 92,51 ms |
| Ocho peticiones simultáneas de la misma imagen, caché fría | 8 descargas | 1 descarga, 8 respuestas |
| Siguiente petición de esa imagen, caché caliente | Caché disponible | 0 descargas adicionales |

En una ejecución de Chromium, el primer pintado se registró a **67 ms** con Internet bloqueado y la petición HTTP de actualización retenida **10 s**. La prueba automática de Descubrir también verifica que la primera lista llega mientras la consulta secundaria sigue bloqueada. Los tiempos dependen del equipo y de los servicios disponibles.

## Transferencia y pausa

Tres repeticiones por escenario. El FTP y el cliente usan el mismo PC. El sondeo sintético consulta configuración; el escenario de Biblioteca limita el listado y el de Descubrir simula fuentes externas. El caso largo mueve 128 MiB. Los demás mueven 24 MiB. Se comprobó SHA-256 del archivo final en cada envío.

| Escenario | Muestras en MB/s | Mediana en MB/s |
| --- | --- | ---: |
| Interfaz inactiva | 116,76 / 117,68 / 116,02 | 116,76 |
| Descubrir | 109,63 / 115,32 / 117,16 | 115,32 |
| Biblioteca | 115,50 / 114,64 / 114,36 | 114,64 |
| Ocho portadas en frío | 113,20 / 112,46 / 110,90 | 112,46 |
| Sondeo periódico | 116,40 / 113,64 / 116,17 | 116,17 |
| Transferencia de 128 MiB | 122,79 / 123,05 / 122,72 | 122,79 |
| Pausa y reanudación | 108,53 / 98,13 / 108,21 | 108,21 |

La prueba local no reprodujo la caída de 50 a 8 MB/s. Las portadas quedaron aproximadamente un 4 % por debajo de la mediana en reposo en estas condiciones. Son solo tres muestras y los resultados no justifican cambiar prioridades FTP ni modificar el protocolo de transferencia. La prueba de reanudación incluye el coste de cerrar y volver a abrir. El servidor puede confirmar un desplazamiento que no coincide exactamente con el último bloque entregado a sendall. El productor de la prueba debe iniciar en ese byte exacto; con esa condición, pasó la comprobación de integridad.

En la app, pausar activa la cancelación del trabajo. Reanudar vuelve a construir el flujo, los medidores y las conexiones desde lo que informa el archivo parcial. Por eso la recuperación al reanudar, por sí sola, no separa TCP, lectura de origen y cálculo mostrado. Las líneas 📤, 📊 y la captura de TCP permiten compararlos.

## Instrumentación y validación

- **PS5D_TIMING=1** activa mediciones de rutas de interés, operaciones secundarias de Descubrir, lectura de arte y portadas, aciertos y fallos de caché, esperas por trabajo en curso, conexiones FTP simultáneas y primer pintado. Las rutas se registran sin consultas y los errores, por tipo. La instrumentación es puntual y no incluye un trazado de todos los hilos, bloqueos y reintentos de la app.
- Estado inicial de la suite: **95 aprobadas**. Estado final: **100 aprobadas** en **20,71 s**, con los mismos dos avisos de escritura anónima del servidor FTP de pruebas.
- **tests/ui_layout.py**: **274 comprobaciones, cero fallos**. Se validaron los tamaños previstos, castellano e inglés, con HTTP local y sin consola conectada. La prueba visual no cubre una biblioteca real.
- Cambios de esta auditoría en **app.py**, **engine.py**, **web/index.html** y **tests/test_tab_performance.py**. La sonda y su guía ya existían en el estado inicial. No hubo commit ni push.

## Límites y siguientes comprobaciones

Falta verificar la carga con servicios públicos reales, un arranque con una Biblioteca real sin conexión y los cambios de consola usando las portadas guardadas por Title ID. No se modificaron el servidor global de hilos, el ritmo de sondeos, la reutilización FTP para portadas, las políticas de prioridad ni el algoritmo de reconexión de la aplicación. La caché de arte comprueba firmas y formatos admitidos, no decodifica por completo cada imagen. La actualización completa de Descubrir todavía se aplica en un lote cuando termina.

En la PS5 real conviene medir primero la configuración de referencia con búfer fijo sin descarga. Después repetir con descarga simultánea y, si reproduce la bajada, repetir con búfer automático bajo esa misma carga. En Wireshark capturar antes del envío y abarcar la bajada, la pausa y la reanudación. Conservar los CSV, la captura y las líneas 📤 y 📊 con sus horas. Los pasos de instalación, captura y lectura de métricas están en [la guía de captura](captura_velocidad.md).


## Revisión de arte y recuperación HTTP

### Orígenes de arte

Tres fallos de conexión o timeout consecutivos del mismo host abren una pausa de dos minutos. Una respuesta del host borra el historial de fallos. Las imágenes válidas en caché se sirven durante la pausa, incluso si su copia ya caducó. Los errores HTTP son respuestas del servidor y no cuentan como fallos de conectividad. Las dos plazas de precarga se adquieren antes de registrar una petición en curso, con lo que la precarga tiene un máximo de dos de las ocho plazas totales. Una solicitud visible de la misma imagen aún comparte la descarga si ya está en curso. El formato se determina por cabecera binaria o raíz SVG, también al leer archivos previamente guardados. Las pruebas incluyen PNG declarado JPEG y JPEG declarado PNG.

### Estado al pausar y reanudar un enlace HTTP

| Estado | Qué conserva o reinicia la aplicación | ¿Puede quedarse degradado durante el trabajo? |
| --- | --- | --- |
| URL final y nodo de CDN | Al volver a preparar el enlace y a construir el origen puede cambiar la URL final. Incluso con la misma URL, las nuevas conexiones TCP vuelven a resolver y conectar según el sistema. | Sí, una sesión puede quedar ligada a un nodo lento. Reiniciar el socket no garantiza otro nodo si DNS o el balanceador devuelven el mismo. |
| Keep-alive de cada trabajador | Nuevos objetos y sockets. Las redirecciones repetidas pueden desactivar esta ruta y pasar a urllib. | Sí. El detector relativo original necesitaba seis muestras y ocho segundos en el rango lento. Una caída generalizada o rangos cortos ya degradados podían pasar sin detección. |
| allowed, ceiling, trouble_t y temporizadores de rampa | Se reconstruyen. En modo rampa se empieza con dos; para otros hosts se empieza con el número configurado. | Sí durante la espera de recuperación o con errores repetidos. Esta versión ya recuperaba el techo tras 90 s; se corrigieron la contabilización de respuestas parciales y el criterio de calma desde el último error, aunque este llegue tras una bajada reciente o cuando solo quede una conexión. |
| Hedging y SlowConn | Nuevos historiales de duraciones, intentos y rescates para los rangos que faltan. | La mediana puede adaptarse a una caída generalizada y dejar de detectarla. La copia de rescate ayuda al siguiente rango atrasado, con una espera y sin garantía de conectar a otro nodo. |
| Ventana de trozos, results y needed | Se descartan los rangos aún no entregados y se recomienza en el byte confirmado por FTP. | Un hueco al principio de la ventana puede dejar esperando el envío aunque haya muchos rangos listos detrás. La admisión vuelve a comprobar el límite de conexiones después de esperar espacio en la ventana. |
| LIMITER y cubo de tokens | Es global y compartido. **No se reinicia** al pausar. Con límite cero sale sin modificar el cubo. | Un límite positivo sí puede fijar la velocidad. Los tokens se reponen con el tiempo, también durante una pausa. Un límite fijo no explica por sí solo un techo nuevo tras varios minutos. |
| _SendWatch | Nueva referencia de velocidad, edad y contador de reaperturas útiles o inútiles. | El observador puede dejar de intentar reaperturas cuando no dan mejora. Solo ve el tiempo de envío al socket FTP y no detecta un origen HTTP lento. |
| STOR, control FTP y socket TCP de datos | Se cierran y se abre una sesión nueva. El envío continúa con el desplazamiento del parcial que confirma SIZE. | Sí, por restricciones del receptor o el estado TCP. La prueba HTTP no atribuye la caída real a este camino. |
| Medidores de la interfaz y _Diag | Se crean medidores nuevos. _Diag pierde históricos e intervalos previos; no controla el caudal. | Hay suavizado y desfase de muestras. Eso puede cambiar la cifra mostrada durante el arranque, pero no reduce por sí mismo los bytes entregados. |

### Reproducción y cambios

- El servidor HTTP/1.1 en loopback sirvió dos rangos rápidos por socket y luego retardó cada MiB. Con la renovación desactivada, los últimos seis rangos quedaron alrededor de **50 MB/s** en una sola conexión. Activada, después de dos rangos lentos la conexión se cerró al terminar el rango y los siguientes volvieron a la velocidad local inicial. Los ocho rangos conservaron exactamente los bytes esperados. Lecturas de ejemplo con renovación: **762, 848, 43, 50, 914, 918, 50 y 50 MB/s**. Las cifras altas son de loopback y solo demuestran la recuperación relativa.
- El criterio nuevo compara cada socket consigo mismo. Dos rangos completos de al menos 1 MiB por debajo del 45 % de su mejor tasa abren una sesión nueva para el próximo rango. La renovación no repite los datos ya descargados ni baja por sí misma la concurrencia. SlowConn y el rescate siguen cubriendo los rangos que se atascan durante su lectura.
- Otro ensayo cortó una respuesta antes de completar el rango. El registro mostró la reducción de dos a una conexión y la recuperación hasta tres sin pausar. Se acortó la espera de recuperación en esa prueba. La app conserva los intervalos normales de 20 s de calma para la rampa, 90 s para probar más techo tras rechazos y 120 s para recuperar concurrencia fuera de rampa.
- Un host de LIMITED_HOSTS **empieza** con dos conexiones en el envío por rangos. Dos conexiones de 4 MB/s explicarían 8 MB/s mientras dure esa limitación. No hay un tope fijo de dos en ese camino. Un rechazo puede reducir el techo y se recupera gradualmente si cesan los errores. La ruta sin soporte de rangos usa un único flujo. Se desconoce el alojamiento y el host final del enlace de EOL. Conviene pedir solo el nombre del host y las líneas 📊/📤 antes y después de reanudar, sin compartir el enlace completo ni sus parámetros.
- El registro nuevo identifica explícitamente la renovación como **descarga HTTP** y tiene traducción en I18N_RX. Para interpretar la sesión real, cruzar las conexiones en uso, permitidas y su techo de 📊 con el siguiente rango pendiente y con los tiempos de espera y sendall de 📤. Esto separa los casos de descarga sin datos, límite de concurrencia y envío FTP ocupado.

Validación de esta revisión. La suite completa dio **105 aprobadas** en **24,12 s** con los dos avisos habituales de pyftpdlib. Chromium local completó **274 comprobaciones, cero fallos**.
