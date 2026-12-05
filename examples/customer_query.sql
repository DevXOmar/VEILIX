SELECT c.full_name AS client, a.balance
FROM customers c
JOIN accounts a ON a.customer_id = c.id
WHERE a.id = 1;
