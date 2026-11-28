# KairosWeb 4.8.13 · PWA v1

El icono del iPhone abre el Portafolio en `/pwa/`. La PWA incluye Portafolio, Balancer y Órdenes. Forecast se consulta desde la versión web.

- **Balancer** abre en Web y PWA con la política del MASTER. Si la reserva automática está desactivada, muestra el escenario de consulta con 0 USDT de compras Balancer. Los ingresos hipotéticos de ventas quedan separados del presupuesto.
- **Órdenes** usa una tabla de dos pivotes. Si P2 es menor, muestra objetivos de venta y extensiones al alza con las unidades libres en Exchange. Si P2 es mayor, muestra objetivos de compra y extensiones a la baja con el presupuesto ya asignado al token. El reparto inicial sale del MASTER. Las ediciones son locales y requieren que todos los niveles sumen 100 %.

Configuración está disponible en la Web. En Órdenes de la PWA, los pivotes se muestran como P1 y P2 con la fecha UTC en la tercera columna.

El acceso a la PWA usa el usuario y la contraseña de KairosWeb.

Pulsa A± en la barra superior para recorrer los tamaños de texto. Tras el 130 %, el botón vuelve al 90 %. Kairos guarda la preferencia en el navegador.

En Seguimiento del portafolio, Precio Spot aparece justo después de Token.

## Publicar en Render

1. Copia el contenido del ZIP a la raíz del repositorio conectado a KairosWeb.
2. Publica la versión. Render instala las dependencias desde `requirements.txt`.
3. Comprueba que `/health` muestra 4.8.13 y que puedes iniciar sesión en `/pwa/`.
