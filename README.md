# KairosWeb 4.8.38 · PWA v1

El icono del iPhone abre Horizonte en `/pwa/` y continúa a Portafolio en `/pwa/portafolio`. Si la sesión ha caducado, el acceso se solicita antes de consultar los datos. Al entrar a Portafolio desde la Web o la PWA se reutiliza una observación Spot válida de menos de 60 segundos o se consulta KuCoin automáticamente, con Binance como respaldo según la política vigente. La PWA incluye Portafolio, Balancer y Órdenes. Forecast se consulta desde la versión web.

- **Balancer** presenta una sección en Web y PWA. La primera tabla muestra ventas SOBRE y compras INFRA financiadas con ingresos brutos simulados y reserva Balancer libre, si existe. La segunda tabla compara el peso actual, meta y peso tras ambas operaciones. Custodia recupera las transferencias sugeridas de Exchange a HODL o Core en Web y PWA. Usa posiciones y metas por Tier publicadas, respeta las reservas SELL y muestra movimientos mayores al 5 % de las unidades del token. El detalle compara la distribución actual, la meta y la posterior a las transferencias simuladas.
- En Órdenes Web y PWA, BTC es el token inicial y cambiarlo carga de inmediato P1, P2 y Spot, ordenados de mayor a menor por precio. En iPhone, la PWA muestra el nivel, el precio objetivo por token, el reparto y, en ventas, las unidades estimadas por nivel. En ventas se muestran solo las extensiones 1.272, 1.618, 2 y 2.618, con un reparto de 100 %. Las compras conservan su cálculo.
- Forecast proyecta O1 como CL + Fib × (CH anterior − CL). El 38.2 % es el valor inicial. En el gráfico, el CH anterior aparece antes de CL y se une mediante un tramo punteado. El CH procede del archivo de pivotes y el CL propuesto solo se ajusta a la baja con semanas UTC completas verificadas. Los pivotes protegidos conservan su valor. HYPE usa la referencia anterior de 97.98 USDC con fecha semanal pendiente y ONDO usa 2.145 USDT para la semana del 16 de diciembre de 2024 UTC. Al final figura la Composición Final Post-O5.
- Órdenes etiqueta el escenario semanal con COMPRAR o VENDER en Web y PWA.
- Las rutas web anteriores de Compras y Ventas redirigen a Órdenes. Forecast sigue disponible en la Web.
- **Órdenes** usa una tabla de dos pivotes. Si P2 es menor, muestra objetivos de venta y extensiones al alza con las unidades libres en Exchange. Si P2 es mayor, muestra objetivos de compra y extensiones a la baja con el presupuesto ya asignado al token. Cada token puede tener un reparto de compra y otro de venta. En Web, el reparto guardado tiene prioridad sobre la referencia general del Master. Aplicar actualiza la simulación local. Guardar publica el reparto del lado que corresponde al tramo semanal en 12_PARAMETROS_KAIROS y requiere sesión administrativa activa e identidad editora de Google Sheets en Render. Todos los niveles deben sumar 100 %. La PWA consulta el reparto guardado y, en su ausencia, usa los porcentajes publicados del Master. Las unidades estimadas aplican el reparto al saldo libre en Exchange, descontadas las unidades reservadas.

En la Web, **Historial** permite consultar órdenes confirmadas y ejecutadas por token y período relativo en hora de Lima. Last year es el período inicial. Cuando falta la hora confirmada de ejecución, Historial indica si muestra la fecha contable o la de registro de gestión, incluso si esta última está archivada. El resultado indica cuántas órdenes sin fecha quedaron fuera del filtro. El precio por unidad muestra el promedio de ejecución ponderado por unidades, el precio registrado o el precio límite o previsto en órdenes confirmadas. El importe se indica en la moneda original y representa el bruto ejecutado o el compromiso de la orden confirmada.

Configuración está disponible en la Web. Cuando el MASTER desactiva la reserva automática, Objetivos de gestión muestra el estado de Balancer y permite editar los demás objetivos sin publicar parámetros de reserva. En Órdenes, P1 y P2 muestran su fecha UTC.

El acceso a la PWA usa el usuario y la contraseña de KairosWeb.

Pulsa A± en la barra superior para recorrer los tamaños de texto. Tras el 130 %, el botón vuelve al 90 %. Kairos guarda la preferencia en el navegador.

En Seguimiento del portafolio, Precio Spot aparece justo después de Token.

## Publicar en Render

1. Aplica el parche sobre la versión 4.8.33 a 4.8.37 en la raíz del repositorio conectado a KairosWeb.
2. Publica la versión. Render instala las dependencias desde `requirements.txt`.
3. Comprueba que `/health` muestra 4.8.38 y que puedes iniciar sesión en `/pwa/`.
