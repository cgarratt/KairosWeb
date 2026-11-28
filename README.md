# KairosWeb 4.8.23 · PWA v1

El icono del iPhone abre el Portafolio en `/pwa/`. La PWA incluye Portafolio, Balancer y Órdenes. Forecast se consulta desde la versión web.

- **Balancer** presenta una sección en Web y PWA. La primera tabla muestra ventas SOBRE y compras INFRA financiadas con ingresos brutos simulados y reserva Balancer libre, si existe. La segunda tabla compara el peso actual, meta y peso tras ambas operaciones.
- En Órdenes Web, BTC es el token inicial y cambiarlo carga de inmediato P1, P2 y Spot, ordenados de mayor a menor por precio. Los retrocesos y las extensiones tienen sus propias tablas con un reparto conjunto de 100 %.
- Forecast lista todos los tokens activos. El selector de referencia de O1 conserva hasta dos máximos semanales compatibles. O1 usa los mismos múltiplos Fibonacci que O3 y O5, aplicados al rango entre CL y la referencia semanal. Fib 100 % reproduce el precio de referencia. Los pivotes validados y confirmados quedan fijos. Al final, Forecast muestra la Composición Final Post-O5 con los parámetros predeterminados de la simulación.
- Las rutas web anteriores de Compras y Ventas redirigen a Órdenes. Forecast sigue disponible en la Web.
- **Órdenes** usa una tabla de dos pivotes. Si P2 es menor, muestra objetivos de venta y extensiones al alza con las unidades libres en Exchange. Si P2 es mayor, muestra objetivos de compra y extensiones a la baja con el presupuesto ya asignado al token. El reparto inicial sale del MASTER. Las ediciones son locales y requieren que todos los niveles sumen 100 %.

Configuración está disponible en la Web. En Órdenes de la Web y la PWA, los pivotes se muestran como P1 y P2 con la fecha UTC en la tercera columna.

El acceso a la PWA usa el usuario y la contraseña de KairosWeb.

Pulsa A± en la barra superior para recorrer los tamaños de texto. Tras el 130 %, el botón vuelve al 90 %. Kairos guarda la preferencia en el navegador.

En Seguimiento del portafolio, Precio Spot aparece justo después de Token.

## Publicar en Render

1. Copia el contenido del ZIP a la raíz del repositorio conectado a KairosWeb.
2. Publica la versión. Render instala las dependencias desde `requirements.txt`.
3. Comprueba que `/health` muestra 4.8.23 y que puedes iniciar sesión en `/pwa/`.
