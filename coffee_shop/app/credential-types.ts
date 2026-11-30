export const credentialLabels = {
  food_protection: "Food protection certificate",
  minor_work_permit: "Minor work permit",
};

export type Credential = {
  id: string;
  employee_id: number;
  credential_type: keyof typeof credentialLabels;
  valid_from: string;
  valid_to: string | null;
  document_reference: string | null;
  warning: string | null;
};

export type ExpiringCredential = Omit<Credential, "document_reference"> & {
  valid_to: string;
  first_name: string | null;
  last_name: string | null;
  days_until_expiry: number;
};
