import { useQuery } from "@tanstack/react-query";
import { api, type AccountType, type ActivityRow, type Bank, type MyAccount, type MyRequest, type MyScheduled } from "./api";

export const useMyAccounts = () => useQuery({ queryKey: ["me", "accounts"], queryFn: () => api.get<MyAccount[]>("/me/accounts") });
export const useActivity = () => useQuery({ queryKey: ["me", "activity"], queryFn: () => api.get<ActivityRow[]>("/me/activity?limit=200") });
export const useMyRequests = () => useQuery({ queryKey: ["me", "requests"], queryFn: () => api.get<MyRequest[]>("/me/requests") });
export const useMyScheduled = () => useQuery({ queryKey: ["me", "scheduled"], queryFn: () => api.get<MyScheduled[]>("/me/scheduled") });
export const useBanks = () => useQuery({ queryKey: ["banks"], queryFn: () => api.get<Bank[]>("/banks"), staleTime: 600_000 });
export const useTypes = () => useQuery({ queryKey: ["types"], queryFn: () => api.get<AccountType[]>("/account-types"), staleTime: 600_000 });
/** Invalidate everything a money movement can change. */
export const MONEY_KEYS = [["me"], ["admin"]];
