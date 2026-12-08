# Medir el envío FTP a la PS5

La sonda envía datos desde la memoria del PC con una sola conexión de datos en modo **single**. Abre un **STOR**, pasa bloques de **1 MiB** a sendall y fija **SO_SNDBUF en 4 MiB**. Esa es la configuración de envío de PS5 Directo 3.0.2. La sonda elimina la descarga HTTP de la prueba y deja el resultado en un CSV. Con **--download**, puedes añadir tráfico HTTP de entrada en la misma conexión de red mientras el PC envía a la consola.

## Instalar Wireshark en Windows

1. Abre el navegador y entra en la página oficial de descargas. En **Stable Release**, elige **Windows x64 Installer**. Si tu equipo usa Windows en ARM, elige **Windows Arm64 Installer**. Puedes comprobarlo en **Configuración > Sistema > Acerca de > Tipo de sistema**. [Descargas de Wireshark](https://www.wireshark.org/download.html)
2. Abre el archivo **.exe** desde **Descargas**. Si Windows pregunta si quieres permitir cambios, pulsa **Sí**. En el asistente pulsa **Next** y acepta la licencia.
3. En **Choose Components**, deja marcado **Wireshark** y conserva los componentes predeterminados. **TShark** es opcional para esta guía. Mantén el acceso en el menú Inicio y la ruta de instalación predeterminada.
4. En la pantalla de captura de red, deja marcado **Install Npcap**. Npcap permite capturar tráfico en directo. Si el asistente ofrece **USBPcap**, déjalo sin marcar para esta prueba Wi-Fi o Ethernet.
5. Cuando se abra el instalador de Npcap, acepta su licencia, conserva sus opciones predeterminadas y pulsa **Install** y luego **Finish**. De vuelta en el asistente de Wireshark, completa la instalación. Si Windows pide reiniciar, reinicia. [Guía oficial de instalación](https://www.wireshark.org/docs/wsug_html_chunked/ChBuildInstallWinInstall.html)
6. Abre **Wireshark** desde el menú **Inicio** y comprueba que aparecen tus interfaces de red.

## Preparar la prueba

1. Enciende la PS5 y arranca el servidor FTP que usas con PS5 Directo. Apunta la **IP de la consola** y el **puerto FTP** indicados por el servidor. Suele ser el puerto **2121**.
2. Usa en el PC la misma conexión que usas cuando se produce la bajada. Detén otros envíos a la PS5. Ejecuta una sola instancia de la sonda a la vez.
3. Comprueba que hay al menos **8 GB libres** en la consola. Cada modo sube a **/data/ps5d_probe.bin** y lo borra antes de pasar al siguiente. La sonda comprueba si el archivo existe con **SIZE**, **MLSD** o **NLST** y se detiene cuando lo encuentra. Cuando ambos listados fallan, decide con la respuesta de **SIZE**. Si una ejecución interrumpida dejó un parcial, comprueba de dónde viene antes de borrarlo desde tu cliente FTP.
4. En Windows pulsa **Inicio**, escribe **PowerShell** y abre **Windows PowerShell**. Pega estos comandos y pulsa **Intro** después de cada uno.

```powershell
Set-Location -LiteralPath 'C:\Users\danni\Documents\GitHub\ps5directo'
python --version
Test-Path -LiteralPath '.\tools\speedprobe.py'
```

La última línea debe devolver **True**. La sonda usa la biblioteca estándar de Python. Si Windows no reconoce **python**, prueba **py --version** y usa **py** en su lugar en los comandos de la guía.

## Ejecutar la sonda

1. Cambia la IP del ejemplo por la de tu consola. Si el servidor indica otro puerto, cambia también el número. Escribe estas dos líneas en la misma ventana.

```powershell
$ipPs5 = '192.168.1.50'
$puertoPs5 = 2121
```

2. Haz un envío corto de 64 MiB para comprobar el acceso. Usa otro nombre de CSV si repites un comando.

```powershell
python .\tools\speedprobe.py $ipPs5 --port $puertoPs5 --mode single --size-mib 64 --csv .\ps5-prueba-corta.csv
```

3. Ejecuta la comparación larga. Cada modo envía **8 GB decimales** y usa los mismos datos generados en memoria. **reopen30** cierra la conexión de datos cada 30 segundos aproximadamente, espera la respuesta del servidor, verifica el tamaño remoto y continúa con **REST + STOR**. Si el envío sigue rápido durante los 8 GB, puedes usar **--size-gb 16** si tienes espacio suficiente.

```powershell
python .\tools\speedprobe.py $ipPs5 --port $puertoPs5 --mode both --sndbuf 4m --piece 1m --csv .\ps5-fijo-4m.csv
```

4. Repite en condiciones similares con el búfer que elige Windows. Para comprobar tamaños intermedios, cambia **auto** por **1m** o **256k** y cambia el nombre del CSV en cada ejecución.

```powershell
python .\tools\speedprobe.py $ipPs5 --port $puertoPs5 --mode both --sndbuf auto --piece 1m --csv .\ps5-auto.csv
```

5. Repite la configuración base añadiendo una descarga por rangos. Este archivo público de Hetzner tiene **1 GiB**. La sonda usa **8 conexiones** por defecto, repite los rangos y descarta los datos en memoria. Usa la misma Wi-Fi que en las pruebas anteriores. [Archivos de prueba de Hetzner](https://fsn1-speed.hetzner.com/)

```powershell
$urlDescarga = 'https://fsn1-speed.hetzner.com/1GB.bin'
python .\tools\speedprobe.py $ipPs5 --port $puertoPs5 --mode both --sndbuf 4m --piece 1m --download $urlDescarga --download-conns 8 --csv .\ps5-fijo-4m-con-descarga.csv
```

6. Para aislar el tamaño del bloque, mantén **--sndbuf 4m** y compara **--piece 64k**, **256k**, **1m** o **4m**. Para medir la interferencia del PC, repite la base con **--busy**. Esto activa 16 hilos Python de carga sintética de CPU y GIL con pausas breves, sin tráfico adicional de red.

```powershell
python .\tools\speedprobe.py $ipPs5 --port $puertoPs5 --mode single --sndbuf 4m --piece 1m --busy --csv .\ps5-cpu.csv
```

7. La consola imprime la ruta completa del CSV al empezar. Para ver los CSV de ejemplo, puedes abrir la carpeta desde PowerShell con **explorer .**. Al terminar cada modo verás la media, la mediana, el percentil 10 y los minutos por debajo de 15 MB/s. Para detener la prueba pulsa **Ctrl+C** una vez y deja que la sonda intente borrar el parcial. Conserva el CSV aunque la prueba se interrumpa.

### Cuánto tarda cada prueba larga

Cada modo envía **8 GB decimales**. Los tiempos aproximados dependen de la media del envío a la PS5, también cuando hay descarga simultánea.

| Velocidad media | Un modo (8 GB) | **both** (16 GB entre los dos modos) |
| --- | ---: | ---: |
| 50 MB/s | 2 min 40 s | 5 min 20 s |
| 20 MB/s | 6 min 40 s | 13 min 20 s |
| 8 MB/s | 16 min 40 s | 33 min 20 s |

El comando con descarga simultánea puede consumir varios GB de Internet mientras corre. La tabla cuenta el tiempo del envío FTP y no incluye la preparación ni las comprobaciones finales.

## Leer el CSV

- **timestamp** incluye la fecha, la hora local y su desplazamiento horario. **elapsed_s** cuenta desde el inicio del modo. **interval_s** es la duración real de cada muestra, normalmente un segundo.
- **mb_s** cuenta los bloques cuyo **sendall** terminó durante el intervalo. Puede haber muestras de cero bytes con tiempo dentro de **sendall** si una llamada abarca varios intervalos. **sendall_s** mide la espera en esa llamada. El cierre y la confirmación FTP forman parte del tiempo total del modo.
- **download_mb_s** es la velocidad total de los rangos HTTP leídos por la sonda durante el mismo intervalo. Con la descarga desactivada vale cero.
- **sndbuf_bytes** recoge el tamaño del búfer de salida que devuelve el sistema al abrir el socket.
- **connection_start** y **connection** identifican la conexión al comienzo y al final del intervalo. Los puertos y datos TCP corresponden a **connection**. **socket_open=0** indica que esa conexión ya está cerrada, por ejemplo mientras llega el **226**. Esa fila puede incluir la última lectura tomada justo antes del cierre.
- En Windows, **rtt_ms**, **min_rtt_ms**, **snd_wnd_bytes**, **rcv_wnd_bytes**, **cwnd_bytes** y los contadores de retransmisión proceden de **SIO_TCP_INFO** del socket de datos. **snd_wnd_bytes** es la ventana de envío vista por el PC. **bytes_retrans** y **timeout_episodes** son acumulados por conexión. Para comparar intervalos usa diferencias dentro de la misma conexión. Una celda vacía indica que esa muestra no tiene dato TCP. [Microsoft, TCP_INFO_v0](https://learn.microsoft.com/es-es/windows/win32/api/mstcpip/ns-mstcpip-tcp_info_v0)

## Capturar una bajada con Wireshark

1. Abre Wireshark en el **PC que envía**. En la pantalla inicial selecciona **Wi-Fi** si ese PC está conectado por Wi-Fi, o **Ethernet** si usa cable. Si tienes varias interfaces, abre **Captura > Opciones** y compara las IP de las interfaces con **ipconfig** en PowerShell. Selecciona la interfaz por la que el PC llega a la PS5.
2. En el campo **Filtro de captura**, escribe lo siguiente sustituyendo la IP del ejemplo. Este filtro incluye el puerto de control y los puertos de datos que el FTP negocia aparte.

```text
host 192.168.1.50 and tcp
```

3. Pulsa el botón de **iniciar captura** (aleta azul) **antes de iniciar el envío**. Así quedarán registrados los paquetes iniciales de cada conexión, necesarios para interpretar el escalado de la ventana TCP.
4. Arranca el envío habitual desde PS5 Directo 3.0.2 y deja que la velocidad se estabilice. Cuando se quede cerca de **8 MB/s**, espera **unos 30 segundos** si puedes. Anota la hora de la bajada. Pulsa **Pausar**, anota la hora, pulsa **Reanudar** y deja capturar **30–60 segundos** más. Guarda también las líneas **📤** y **📊** que rodean esos momentos. Puedes repetir la captura en una ejecución separada de la sonda para asociar los flujos a los puertos y horas del CSV.
5. Pulsa el cuadrado rojo de **detener captura**. Abre **Archivo > Guardar como**, elige **pcapng** y guarda, por ejemplo, **ps5-bajada-reanudacion.pcapng**. Una captura FTP puede incluir contenido transferido y credenciales si el servidor las usa. Revisa el archivo antes de compartirlo. Una captura de la sonda contiene datos sintéticos y también sirve para comparar sus modos.
6. Para localizar el flujo, entra en **Estadísticas > Conversaciones > TCP**. Ordena por bytes y busca las conexiones entre el PC y la PS5 que llevan la mayor parte del tráfico. Selecciona un paquete del primer flujo de datos y abre **Estadísticas > Gráficos de flujo TCP**. Mira **Secuencia temporal (Stevens)** para ver la pendiente antes y durante la bajada, **Tiempo de ida y vuelta** para el RTT y **Escalado de ventana** para la ventana anunciada y los bytes pendientes. Repite con el flujo que aparece al reanudar. La vista **tcptrace** también muestra ventanas cero y ACK selectivos. [Guía de gráficos TCP de Wireshark](https://www.wireshark.org/docs/wsug_html_chunked/ChStatTCPStreamGraphs.html)
7. Abre **Analizar > Información experta** y revisa retransmisiones y avisos TCP alrededor de la bajada. Puedes pegar este **filtro de visualización** en la barra superior después de identificar el número del flujo. Sustituye **42** por el valor de **tcp.stream** de tu conexión.

```text
tcp.stream == 42 && (tcp.analysis.zero_window || tcp.analysis.window_full || tcp.analysis.window_update || tcp.analysis.retransmission || tcp.analysis.fast_retransmission)
```

8. Conserva el **.pcapng**, los CSV de la sonda y las líneas **📤/📊** de la app junto con las horas de bajada, pausa y reanudación. Las comparaciones clave son el RTT, la ventana y las retransmisiones de cada flujo en el momento en que cambia la velocidad. [Filtros de captura de Wireshark](https://www.wireshark.org/docs/wsug_html_chunked/ChCapCaptureFilterSection.html)
