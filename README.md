# Turno Inteligente · piloto local

## Abrir la aplicación

En PowerShell, desde esta carpeta:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Abra `http://127.0.0.1:8765` en el mismo equipo. Mantenga abierta la ventana de PowerShell.
En el primer uso cree la cuenta del coordinador (contraseña de 6 caracteres o más).
Después cargue un archivo `.xlsx` con la estructura de exportación de Digiturno.

## Qué se genera con cada Excel

La página principal guarda la importación y genera un borrador de malla. En **Centro de
operación → Abrir análisis completo** están las vistas de operación por hora y oficina,
mapa y apoyos de escenario, malla detallada, capacidad frente a necesidad, pronóstico
con evaluación retrospectiva, simulador de demanda y ausencias, diagnóstico y resultados.
Todas leen el último Excel importado; no usan las cifras fijas de la antigua demo.

En **Programación** el coordinador elige una fecha hábil disponible, marca asesores
ausentes, genera un borrador, puede cambiar franjas y finalmente publica la malla.
Los colaboradores ven únicamente su malla publicada con una cuenta propia.
Si el Excel es antiguo, la app permite ensayar hoy o mañana y advierte que el pronóstico
y la disponibilidad necesitan confirmación.

## Límites del piloto

No recibe datos en vivo de Digiturno. El mapa reproduce datos históricos; los apoyos
allí son pruebas visuales. El simulador calcula escenarios, no resultados medidos.
La meta de 15 minutos, la jornada y las restricciones de personal son supuestos que
Surtigas debe validar antes del uso operativo. La aplicación escucha solo en este equipo.
Para que varios monitores trabajen juntos se necesita desplegarla en un servidor
interno con HTTPS, identidad corporativa y una base de datos compartida.

Los datos persistentes están en `work/turno.sqlite3` dentro de esta carpeta.
Conserve copias de ese archivo si desea mantener cuentas, mallas y decisiones.
