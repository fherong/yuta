export function filterRegisteredUsers(users, searchTerm) {
  const query = searchTerm.trim().toLowerCase();
  if (!query) return users;

  return users.filter((user) => (
    [user.fullname, user.employeeId, user.id].some((value) => (
      value != null && String(value).toLowerCase().includes(query)
    ))
  ));
}
