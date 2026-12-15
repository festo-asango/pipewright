-- Revenue per region for paid orders, largest first.
SELECT c.region,
       count(*)              AS orders,
       round(sum(o.amount), 2) AS revenue
FROM orders o
JOIN customers c ON c.customer_id = o.customer_id
WHERE o.status = 'paid'
GROUP BY c.region
ORDER BY revenue DESC;
